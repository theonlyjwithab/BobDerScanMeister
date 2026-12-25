"""Baut eine signierte Update-Datei (.bobupdate), die ein installiertes Bob selbst einspielt.

Einmalig, vor dem ersten Setup, das verschenkt wird:
    .venv\\Scripts\\python.exe -m tools.build_update --init-key

    Legt den geheimen Signaturschlüssel an (außerhalb des Projekts, Standard:
    %USERPROFILE%\\.bobderscanmeister\\update-signing-key.pem, oder Pfad in BOB_UPDATE_KEY) und schreibt
    den öffentlichen Schlüssel nach bob/update_key.py. Den geheimen Schlüssel sicher aufbewahren:
    Ohne ihn nimmt eine verschenkte Installation keine Updates mehr an (dann hilft nur das große Setup).

Für jedes Update (vorher die Versionsnummer in bob/__init__.py erhöhen):
    .venv\\Scripts\\python.exe -m tools.build_update --notes "Neue Statistik-Seite"

    -> dist\\Bob-Update-<Version>.bobupdate (ein paar hundert KB, passt in jede Mail)
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import re
import sys
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
KEY_MODULE = ROOT / "bob" / "update_key.py"
# Erste Version mit Update-Funktion: ältere Installationen können keine Update-Dateien einspielen
MIN_VERSION = "0.7.0"
SKIP_DIRS = {"__pycache__"}


def key_file() -> Path:
    return Path(os.environ.get("BOB_UPDATE_KEY") or Path.home() / ".bobderscanmeister" / "update-signing-key.pem")


def source_version(source: Path) -> str:
    m = re.search(r'^__version__\s*=\s*"([^"]+)"', (source / "__init__.py").read_text(encoding="utf-8"), re.M)
    if not m:
        raise SystemExit(f"Keine Versionsnummer in {source / '__init__.py'}")
    return m.group(1)


def requirements() -> list[str]:
    lines = (ROOT / "installer" / "requirements.txt").read_text(encoding="utf-8").splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]


def public_key_b64(private) -> str:
    from cryptography.hazmat.primitives import serialization
    raw = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode("ascii")


def load_private(path: Path | None = None):
    from cryptography.hazmat.primitives import serialization
    path = path or key_file()
    if not path.exists():
        raise SystemExit(f"Kein Signaturschlüssel unter {path}. Erst: python -m tools.build_update --init-key")
    return serialization.load_pem_private_key(path.read_bytes(), password=None)


def write_key_module(pub: str) -> None:
    text = KEY_MODULE.read_text(encoding="utf-8")
    text = re.sub(r'^PUBLIC_KEY = ".*"$', f'PUBLIC_KEY = "{pub}"', text, flags=re.M)
    KEY_MODULE.write_text(text, encoding="utf-8")


def init_key() -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    path = key_file()
    if path.exists():
        print("Signaturschlüssel ist schon vorhanden:", path)
        private = load_private(path)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        private = Ed25519PrivateKey.generate()
        path.write_bytes(private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                               serialization.NoEncryption()))
        print("Neuer Signaturschlüssel:", path)
        print("WICHTIG: Diese Datei sicher aufbewahren (z. B. Kopie auf einem USB-Stick) und nie weitergeben.")
    pub = public_key_b64(private)
    write_key_module(pub)
    print("Öffentlicher Schlüssel in", KEY_MODULE.relative_to(ROOT), "eingetragen:", pub)


def collect(source: Path) -> dict[str, bytes]:
    files = {}
    for p in sorted(source.rglob("*")):
        rel = p.relative_to(source)
        if p.is_file() and not SKIP_DIRS.intersection(rel.parts) and p.suffix not in (".pyc", ".pyo"):
            files["bob/" + rel.as_posix()] = p.read_bytes()
    return files


def build_package(source: Path, private, notes: str = "", min_version: str = MIN_VERSION,
                  requires: list[str] | None = None) -> tuple[bytes, dict]:
    files = collect(source)
    manifest = {
        "format": 1,
        "version": source_version(source),
        "min_version": min_version,
        "created": datetime.now().isoformat(timespec="seconds"),
        "notes": notes.strip(),
        "requires": requirements() if requires is None else requires,
        "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
    }
    raw = json.dumps(manifest, ensure_ascii=False, indent=1).encode("utf-8")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", raw)
        z.writestr("manifest.sig", base64.b64encode(private.sign(raw)))
        for digest in sorted(set(manifest["files"].values())):  # Inhalt unter seiner Prüfsumme, ohne Endung
            z.writestr(f"data/{digest}", next(d for n, d in files.items() if manifest["files"][n] == digest))
    return buf.getvalue(), manifest


def main() -> None:
    ap = argparse.ArgumentParser(description="Signierte Update-Datei für Bob bauen")
    ap.add_argument("--init-key", action="store_true", help="Signaturschlüssel anlegen bzw. eintragen")
    ap.add_argument("--notes", default="", help="Was ist neu? (wird vor dem Einspielen angezeigt)")
    ap.add_argument("--min-version", default=MIN_VERSION, help=f"mindestens installierte Version (Standard {MIN_VERSION})")
    ap.add_argument("--source", type=Path, default=ROOT / "bob", help=argparse.SUPPRESS)
    ap.add_argument("--out", type=Path, default=None, help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.init_key:
        init_key()
        return

    private = load_private()
    sys.path.insert(0, str(ROOT))
    from bob import update_key
    if update_key.PUBLIC_KEY != public_key_b64(private):
        raise SystemExit("Der Schlüssel in bob/update_key.py passt nicht zum Signaturschlüssel. "
                         "Installationen mit dem eingetragenen Schlüssel würden dieses Update ablehnen.")
    data, manifest = build_package(args.source, private, args.notes, args.min_version)

    from bob import updates  # Selbstprüfung mit derselben Logik wie die Installation
    updates.read_package(data, update_key.PUBLIC_KEY)

    DIST.mkdir(exist_ok=True)
    out = args.out or DIST / f"Bob-Update-{manifest['version']}{updates.SUFFIX}"
    out.write_bytes(data)
    print(f"Fertig: {out} ({len(data) / 1024:.0f} KB, {len(manifest['files'])} Dateien, "
          f"Version {manifest['version']}, setzt mindestens {manifest['min_version']} voraus)")


if __name__ == "__main__":
    main()
