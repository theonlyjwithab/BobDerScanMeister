"""Updates per Datei (.bobupdate): prüfen, bereitlegen, einspielen, Ergebnis melden.

Eine Update-Datei ist ein Zip mit
  manifest.json  Version, Mindestversion, benötigte Pakete, SHA-256 jeder Datei, Änderungshinweise
  manifest.sig   Ed25519-Signatur über manifest.json (geheimer Schlüssel nur beim Entwickler)
  data/<sha256>  der neue Programmcode, je Datei unter ihrer Prüfsumme. Die echten Namen
                 (bob/...) stehen nur im Manifest: Mailprogramme sperren Anhänge, in denen
                 Dateien wie *.js oder *.py liegen, Namen ohne Endung lassen sie durch.)

Ablauf: Hochladen -> Signatur, Prüfsummen und Verträglichkeit prüfen -> nach <Programmordner>/bob.new
entpacken. Beim Einspielen startet Bob den Helfer (update_helper.py, eigener Prozess) und beendet
sich. Der Helfer tauscht bob/ gegen bob.new/ aus (alt bleibt als bob.old/), startet Bob neu und
schaltet auf die alte Fassung zurück, wenn die neue nicht hochkommt.

Nur Bobs eigener Code wird ersetzt. Python, Pakete, llama.cpp und KI-Modell kommen nur mit dem
großen Setup; eine Update-Datei, die andere Paketversionen braucht, wird abgelehnt.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import shutil
import subprocess
import sys
import zipfile
from importlib import metadata
from pathlib import Path, PurePosixPath
from typing import Any

from bob import __version__, config, lifecycle, update_key

log = logging.getLogger("bob")

FORMAT = 1
SUFFIX = ".bobupdate"
MAX_PACKAGE = 50_000_000      # Bytes der Update-Datei
MAX_UNPACKED = 150_000_000    # Bytes entpackt (Schutz vor Zip-Bomben)
META = ("manifest.json", "manifest.sig")


class UpdateError(Exception):
    """Update-Datei ist ungültig oder passt nicht zu dieser Installation (Text für die Oberfläche)."""


# --------------------------------------------------------------------------- Umgebung

def app_root() -> Path:
    """Programmordner: enthält bob/ und (installiert) python/."""
    return Path(__file__).resolve().parent.parent


def installed(root: Path | None = None) -> bool:
    """Läuft Bob aus dem Programmordner des Installers (und nicht aus der Entwicklungsumgebung)?"""
    root = root or app_root()
    py = (root / "python").resolve()
    return (py / "python.exe").exists() and Path(sys.executable).resolve().parent == py


def parse_version(v: str) -> tuple[int, ...]:
    try:
        return tuple(int(x) for x in v.strip().split("."))
    except ValueError as e:
        raise UpdateError(f"Ungültige Versionsnummer: {v!r}") from e


def _staged_file() -> Path:
    return config.data_dir() / "update_staged.json"


def _result_file() -> Path:
    return config.data_dir() / "update_result.json"


# --------------------------------------------------------------------------- Prüfen

def _safe_path(name: str) -> bool:
    p = PurePosixPath(name)
    return (not name.startswith("/") and "\\" not in name and ":" not in name
            and ".." not in p.parts and len(p.parts) >= 2 and p.parts[0] == "bob")


def read_package(data: bytes, public_key: str | None = None) -> tuple[dict[str, Any], zipfile.ZipFile]:
    """Signatur und Inhalt prüfen; gibt das Manifest und das geöffnete Zip zurück."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    key = update_key.PUBLIC_KEY if public_key is None else public_key
    if not key:
        raise UpdateError("Diese Installation hat keinen Update-Schlüssel und nimmt deshalb keine Updates an.")
    if len(data) > MAX_PACKAGE:
        raise UpdateError("Die Datei ist zu groß für ein Update.")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        names = set(z.namelist())
        raw, sig = z.read("manifest.json"), z.read("manifest.sig")
    except (zipfile.BadZipFile, KeyError) as e:
        raise UpdateError("Das ist keine Update-Datei für Bob.") from e
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(key)).verify(base64.b64decode(sig), raw)
    except (InvalidSignature, ValueError) as e:
        raise UpdateError("Die Update-Datei ist nicht echt signiert oder wurde verändert. "
                          "Bitte nicht einspielen und beim Absender nachfragen.") from e

    m = json.loads(raw)
    if m.get("format") != FORMAT:
        raise UpdateError("Diese Update-Datei braucht eine neuere Bob-Version (anderes Dateiformat).")
    files: dict[str, str] = m.get("files") or {}
    if not files or not all(_safe_path(n) for n in files):
        raise UpdateError("Die Update-Datei enthält ungültige Pfade.")
    blobs = {_blob(d) for d in files.values()}
    extra = names - blobs - set(META) - {n for n in names if n.endswith("/")}
    missing = blobs - names
    if extra or missing:
        raise UpdateError("Der Inhalt der Update-Datei passt nicht zu ihrer Liste.")
    total = 0
    for blob in blobs:
        total += z.getinfo(blob).file_size
        if total > MAX_UNPACKED:
            raise UpdateError("Die Update-Datei ist entpackt zu groß.")
        if hashlib.sha256(z.read(blob)).hexdigest() != blob.removeprefix("data/"):
            raise UpdateError("Prüfsumme stimmt nicht: Die Update-Datei ist beschädigt.")
    if "bob/__init__.py" not in files:
        raise UpdateError("Die Update-Datei enthält kein vollständiges Bob.")
    return m, z


def _blob(digest: str) -> str:
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise UpdateError("Die Update-Datei enthält ungültige Prüfsummen.")
    return f"data/{digest}"


def installed_version(dist: str) -> str | None:
    try:
        return metadata.version(dist)
    except metadata.PackageNotFoundError:
        return None


def check_compatible(m: dict[str, Any], current: str = __version__, version_of=installed_version) -> None:
    new, cur = parse_version(m["version"]), parse_version(current)
    if new <= cur:
        raise UpdateError(f"Version {m['version']} ist nicht neuer als die installierte ({current}).")
    if parse_version(m.get("min_version") or "0") > cur:
        raise UpdateError(f"Dieses Update setzt mindestens Version {m['min_version']} voraus "
                          f"(installiert: {current}). Bitte zuerst das vollständige Setup installieren.")
    wrong = []
    for req in m.get("requires") or []:
        name, _, want = req.partition("==")
        have = version_of(name.strip())
        if want and have != want.strip():
            wrong.append(f"{name.strip()} {want.strip()} (vorhanden: {have or 'fehlt'})")
    if wrong:
        raise UpdateError("Dieses Update braucht andere Programmbausteine und geht nur mit dem "
                          "vollständigen Setup: " + ", ".join(wrong))


# --------------------------------------------------------------------------- Bereitlegen

def summary(m: dict[str, Any]) -> dict[str, Any]:
    return {"version": m["version"], "notes": m.get("notes") or "", "created": m.get("created")}


def stage(data: bytes, root: Path | None = None, current: str = __version__, version_of=installed_version,
          public_key: str | None = None) -> dict[str, Any]:
    """Update prüfen und nach <Programmordner>/bob.new entpacken, noch ohne es einzuspielen."""
    root = root or app_root()
    if root == app_root() and not installed(root):
        raise UpdateError("Updates lassen sich nur in der installierten Version einspielen, "
                          "nicht in der Entwicklungsumgebung.")
    m, z = read_package(data, public_key)
    check_compatible(m, current, version_of)
    target = root / "bob.new"
    shutil.rmtree(target, ignore_errors=True)
    for name, digest in m["files"].items():
        out = root / "bob.new" / PurePosixPath(name).relative_to("bob")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(z.read(_blob(digest)))
    info = summary(m)
    _staged_file().write_text(json.dumps(info, ensure_ascii=False), encoding="utf-8")
    log.info("Update %s bereitgelegt", m["version"])
    return info


def staged(root: Path | None = None) -> dict[str, Any] | None:
    root = root or app_root()
    f = _staged_file()
    if not f.exists() or not (root / "bob.new" / "__init__.py").exists():
        return None
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except ValueError:
        return None


def discard(root: Path | None = None) -> None:
    shutil.rmtree((root or app_root()) / "bob.new", ignore_errors=True)
    _staged_file().unlink(missing_ok=True)


# --------------------------------------------------------------------------- Einspielen

def restart_command() -> list[str]:
    args = [a for a in lifecycle.argv if a != "--no-browser"]
    return [sys.executable, "-m", "bob", *args, "--no-browser"]


def apply(port: int, root: Path | None = None) -> dict[str, Any]:
    """Helfer starten und Bob beenden; der Helfer tauscht den Code aus und startet Bob neu."""
    import os

    root = root or app_root()
    info = staged(root)
    if not info:
        raise UpdateError("Es ist kein Update bereitgelegt.")
    helper = config.data_dir() / "update_helper.py"
    shutil.copy2(Path(__file__).with_name("update_helper.py"), helper)
    cmd = [sys.executable, "-I", str(helper),
           "--pid", str(os.getpid()), "--root", str(root), "--port", str(port),
           "--from", __version__, "--to", info["version"],
           "--result", str(_result_file()), "--staged", str(_staged_file()),
           "--log", str(config.data_dir() / "update.log"), "--", *restart_command()]
    flags = 0
    if os.name == "nt":
        flags = 0x08000000 | 0x00000200  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen(cmd, cwd=str(root), creationflags=flags | (0x01000000 if os.name == "nt" else 0),
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:  # Job ohne Erlaubnis zum Herauslösen (CREATE_BREAKAWAY_FROM_JOB)
        subprocess.Popen(cmd, cwd=str(root), creationflags=flags,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    log.info("Update auf %s wird eingespielt, Bob beendet sich", info["version"])
    lifecycle.request_exit()
    return info


# --------------------------------------------------------------------------- Ergebnis

_last_result: dict[str, Any] | None = None


def load_result() -> None:
    """Ergebnis des letzten Updates übernehmen (wird einmal in der Oberfläche gezeigt). Der Helfer
    schreibt es erst, wenn die neue Fassung schon läuft; deshalb fragt status() jedes Mal nach."""
    global _last_result
    f = _result_file()
    if f.exists():
        try:
            _last_result = json.loads(f.read_text(encoding="utf-8"))
            log.info("Ergebnis des Updates: %s", _last_result)
        except ValueError:
            _last_result = None
        f.unlink(missing_ok=True)


def last_result() -> dict[str, Any] | None:
    return _last_result


def dismiss_result() -> None:
    global _last_result
    _last_result = None


def status() -> dict[str, Any]:
    load_result()
    return {"installed": installed(), "key": bool(update_key.PUBLIC_KEY), "staged": staged(),
            "result": _last_result}
