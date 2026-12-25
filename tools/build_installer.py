"""Baut den Windows-Installer: alles in einem Paket, auf dem Ziel-PC muss nichts vorinstalliert sein.

Aufruf (im Projektordner):
    .venv\\Scripts\\python.exe -m tools.build_installer            # Programmordner + Setup.exe
    .venv\\Scripts\\python.exe -m tools.build_installer --no-setup # nur Programmordner build\\app

Ablauf:
 1. Python 3.13 "embeddable" (offizielles Zip von python.org) nach build\\app\\python
 2. Laufzeit-Pakete aus installer\\requirements.txt (nur fertige Windows-Pakete) dazu
 3. Bob-Code, llama.cpp, KI-Modell und Sprachpaket (aus vendor\\, siehe tools.fetch_vendor)
 4. Microsoft-C++-Laufzeit für llama.cpp neben llama-server.exe (vom Hersteller zur
    Weitergabe freigegeben), Programmsymbol, Lizenztexte
 5. Inno Setup (ISCC.exe, ab 6.5.2) baut dist\\BobDerScanmeister-Setup-<Version>.exe

Es werden nur öffentliche Programmdateien heruntergeladen, es werden keine Daten gesendet.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

from tools.fetch_vendor import LLAMA_BUILD, MODEL_NAME, download

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
APP = BUILD / "app"
CACHE = BUILD / "downloads"
VENDOR = ROOT / "vendor"

PY_VERSION = "3.13.9"
PY_TAG = "313"
PY_URL = f"https://www.python.org/ftp/python/{PY_VERSION}/python-{PY_VERSION}-embed-amd64.zip"

VC_RUNTIME = ["msvcp140.dll", "vcruntime140.dll", "vcruntime140_1.dll"]

LICENSES = {
    "llama.cpp-MIT.txt": f"https://raw.githubusercontent.com/ggml-org/llama.cpp/{LLAMA_BUILD}/LICENSE",
    "Qwen3.5-Apache-2.0.txt": "https://huggingface.co/Qwen/Qwen3.5-4B/resolve/main/LICENSE",
    "tessdata_fast-Apache-2.0.txt": "https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/4.1.0/LICENSE",
}


def version() -> str:
    from tools.build_update import source_version
    return source_version(ROOT / "bob")


def require_update_key() -> None:
    """Ohne öffentlichen Schlüssel könnte die Installation später keine Update-Datei annehmen."""
    from tools.build_update import key_file, load_private, public_key_b64
    text = (ROOT / "bob" / "update_key.py").read_text(encoding="utf-8")
    if 'PUBLIC_KEY = ""' in text:
        raise SystemExit("Kein Update-Schlüssel eingetragen: diese Installation könnte nie Updates annehmen.\n"
                         "Erst ausführen: python -m tools.build_update --init-key\n"
                         "(oder bewusst ohne: --ohne-updates)")
    if key_file().exists() and public_key_b64(load_private()) not in text:
        raise SystemExit("bob/update_key.py passt nicht zum Signaturschlüssel " + str(key_file()))


def cached(url: str, name: str) -> Path:
    CACHE.mkdir(parents=True, exist_ok=True)
    dest = CACHE / name
    if not dest.exists():
        print("Lade", url)
        download(url, dest)
    return dest


def step(text: str) -> None:
    print(f"\n== {text}", flush=True)


def build_python() -> Path:
    step(f"Python {PY_VERSION} (embeddable)")
    target = APP / "python"
    with zipfile.ZipFile(cached(PY_URL, f"python-{PY_VERSION}-embed-amd64.zip")) as z:
        z.extractall(target)
    # ._pth legt den Suchpfad fest: Standardbibliothek, Pakete, Programmordner (für "bob")
    (target / f"python{PY_TAG}._pth").write_text(
        f"python{PY_TAG}.zip\n.\nLib\\site-packages\n..\nimport site\n", encoding="ascii")
    return target


def install_packages(python_dir: Path) -> None:
    step("Pakete")
    site = python_dir / "Lib" / "site-packages"
    site.mkdir(parents=True, exist_ok=True)
    subprocess.run([
        sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--no-compile",
        "--target", str(site), "--only-binary=:all:", "--platform", "win_amd64",
        "--python-version", PY_TAG, "--implementation", "cp",
        "-r", str(ROOT / "installer" / "requirements.txt"),
    ], check=True)
    for p in site.glob("*/__pycache__"):
        shutil.rmtree(p, ignore_errors=True)
    shutil.rmtree(site / "bin", ignore_errors=True)


def copy_tree(src: Path, dst: Path, skip=lambda p: False) -> None:
    for p in src.rglob("*"):
        rel = p.relative_to(src)
        if "__pycache__" in rel.parts or skip(rel):
            continue
        out = dst / rel
        if p.is_dir():
            out.mkdir(parents=True, exist_ok=True)
        else:
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, out)


def copy_app() -> None:
    step("Bob")
    copy_tree(ROOT / "bob", APP / "bob")
    from bob import icon
    icon.save_ico(APP / "bob.ico")


def copy_vendor() -> None:
    step("llama.cpp, KI-Modell, Sprachpaket")
    need = [VENDOR / "llama" / "llama-server.exe", VENDOR / "models" / MODEL_NAME,
            VENDOR / "tesseract" / "tessdata" / "deu.traineddata"]
    missing = [str(p) for p in need if not p.exists()]
    if missing:
        raise SystemExit("Fehlt (erst python -m tools.fetch_vendor ausführen):\n  " + "\n  ".join(missing))
    llama = APP / "vendor" / "llama"
    llama.mkdir(parents=True, exist_ok=True)
    # nur der Server und seine Bibliotheken, nicht die übrigen llama-Werkzeuge
    for p in (VENDOR / "llama").iterdir():
        if p.suffix.lower() == ".dll" or p.name in ("llama-server.exe",) or p.name.startswith("LICENSE"):
            shutil.copy2(p, llama / p.name)
    system32 = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32"
    for name in VC_RUNTIME:
        src = system32 / name
        if not src.exists():
            raise SystemExit(f"{src} fehlt: Microsoft Visual C++ Redistributable (x64) installieren")
        shutil.copy2(src, llama / name)
    models = APP / "vendor" / "models"
    models.mkdir(parents=True, exist_ok=True)
    model = models / MODEL_NAME
    src_model = VENDOR / "models" / MODEL_NAME
    if not model.exists() or model.stat().st_size != src_model.stat().st_size:
        print("kopiere Modell …", flush=True)
        shutil.copy2(src_model, model)
    copy_tree(VENDOR / "tesseract", APP / "vendor" / "tesseract")


def write_licenses(python_dir: Path) -> None:
    step("Lizenzen")
    lic = APP / "Lizenzen"
    lic.mkdir(exist_ok=True)
    for name, url in LICENSES.items():
        shutil.copy2(cached(url, name), lic / name)
    shutil.copy2(python_dir / "LICENSE.txt", lic / "Python-PSF.txt")
    if (VENDOR / "llama" / "LICENSE-LLVM-OpenMP").exists():
        shutil.copy2(VENDOR / "llama" / "LICENSE-LLVM-OpenMP", lic / "LLVM-OpenMP.txt")
    lines = [
        "BobDerScanmeister enthält folgende Fremdprogramme (Lizenztexte in diesem Ordner",
        "bzw. bei den Python-Paketen in python\\Lib\\site-packages\\<paket>.dist-info):",
        "",
        f"- Python {PY_VERSION} (PSF-Lizenz)",
        f"- llama.cpp {LLAMA_BUILD} (MIT), inkl. LLVM OpenMP",
        f"- KI-Modell {MODEL_NAME}: Qwen3.5-4B von Alibaba/Qwen, GGUF von unsloth (Apache-2.0)",
        "- Tesseract-Sprachpaket deu, tessdata_fast 4.1.0 (Apache-2.0)",
        "- Microsoft Visual C++ Laufzeit (weitergebbare Dateien laut Microsoft-Lizenz)",
        "- PyMuPDF / MuPDF inkl. Tesseract (AGPL-3.0), Quelltext: https://github.com/pymupdf/PyMuPDF",
        "- pystray (LGPL-3.0), Pillow (MIT-CMU), NumPy (BSD), PyYAML (MIT),",
        "  FastAPI, Starlette, Pydantic, uvicorn, AnyIO und weitere (MIT/BSD)",
        "",
    ]
    (lic / "LIESMICH.txt").write_text("\n".join(lines), encoding="utf-8")


def smoke_test(python_dir: Path) -> None:
    step("Selbsttest der mitgelieferten Umgebung")
    code = ("import bob.server, pymupdf, pystray, PIL; from bob.analysis import ocr; from bob import llm, updates; "
            "import cryptography.hazmat.primitives.asymmetric.ed25519; "
            "assert ocr.available(), 'Sprachpaket'; assert llm.available(), 'KI'; print('ok', pymupdf.VersionBind)")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "BOB_", "TESSDATA"))}
    subprocess.run([str(python_dir / "python.exe"), "-c", code], check=True, cwd=str(APP), env=env)


def find_iscc() -> Path | None:
    for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
        if base:
            for name in ("Inno Setup 6", "Inno Setup 7"):
                p = Path(base) / name / "ISCC.exe"
                if p.exists():
                    return p
    found = shutil.which("iscc")
    return Path(found) if found else None


def build_setup() -> Path | None:
    step("Installer (Inno Setup)")
    iscc = find_iscc()
    if not iscc:
        print("Inno Setup ist nicht installiert (https://jrsoftware.org/isdl.php, ab 6.5.2).\n"
              "Der fertige Programmordner liegt in", APP)
        return None
    v = version()
    subprocess.run([str(iscc), f"/DAppVersion={v}", str(ROOT / "installer" / "bob.iss")], check=True)
    out = ROOT / "dist" / f"BobDerScanmeister-Setup-{v}.exe"
    print("Fertig:", out, f"({out.stat().st_size / 1e9:.2f} GB)")
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-setup", action="store_true", help="nur build\\app bauen, keine Setup.exe")
    ap.add_argument("--ohne-updates", action="store_true", help="ohne Update-Schlüssel bauen (nimmt keine Updates an)")
    args = ap.parse_args()
    if sys.platform != "win32":
        raise SystemExit("Der Installer wird unter Windows gebaut")
    if not args.ohne_updates:
        require_update_key()

    # Alles außer dem großen Modell neu aufbauen (Modell wird nur kopiert, wenn es sich ändert)
    for sub in ("python", "bob", "vendor/llama", "vendor/tesseract", "Lizenzen"):
        shutil.rmtree(APP / sub, ignore_errors=True)
    APP.mkdir(parents=True, exist_ok=True)

    python_dir = build_python()
    install_packages(python_dir)
    copy_app()
    copy_vendor()
    write_licenses(python_dir)
    smoke_test(python_dir)
    size = sum(p.stat().st_size for p in APP.rglob("*") if p.is_file())
    print(f"\nProgrammordner: {APP} ({size / 1e9:.2f} GB)")
    if not args.no_setup:
        build_setup()


if __name__ == "__main__":
    main()
