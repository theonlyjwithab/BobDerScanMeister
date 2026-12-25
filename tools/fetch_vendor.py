"""Lädt die mitgelieferten Fremdprogramme nach vendor/ (für Entwicklung und Installer).

Aufruf: .venv\\Scripts\\python.exe -m tools.fetch_vendor [--cpu]

- llama.cpp (llama-server), Vulkan-Build: nutzt die integrierte Intel-Arc-Grafik, läuft sonst auf der CPU
- KI-Modell (GGUF), Lizenz Apache-2.0
- Tesseract-Sprachpaket Deutsch (tessdata_fast, Apache-2.0) für Scans ohne Textebene;
  die Texterkennung selbst steckt schon in PyMuPDF

Es werden nur öffentliche Programmdateien heruntergeladen, es werden keine Daten gesendet.
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "vendor"

LLAMA_BUILD = "b13335"
LLAMA_URL = "https://github.com/ggml-org/llama.cpp/releases/download/{b}/llama-{b}-bin-win-{flavor}-x64.zip"
MODEL_NAME = "Qwen3.5-4B-Q4_K_M.gguf"
MODEL_URL = "https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/resolve/main/" + MODEL_NAME
TESSDATA_URL = "https://github.com/tesseract-ocr/tessdata_fast/raw/4.1.0/deu.traineddata"
TESSDATA_SHA256 = "19d219bbb6672c869d20a9636c6816a81eb9a71796cb93ebe0cb1530e2cdb22d"


def download(url: str, dest: Path, tries: int = 3) -> None:
    for attempt in range(1, tries + 1):
        try:
            return _download(url, dest)
        except OSError as e:
            if attempt == tries:
                raise
            print(f"  Download unterbrochen ({e}), neuer Versuch …", flush=True)
            time.sleep(3 * attempt)


def _download(url: str, dest: Path) -> None:
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "BobDerScanmeister-setup"})
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        last = -1
        while chunk := r.read(1 << 20):
            f.write(chunk)
            done += len(chunk)
            pct = int(done * 100 / total) if total else 0
            if pct // 10 != last:
                last = pct // 10
                print(f"  {dest.name}: {done / 1e6:.0f} / {total / 1e6:.0f} MB", flush=True)
    tmp.replace(dest)


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch_llama(flavor: str) -> None:
    target = VENDOR / "llama"
    if (target / "llama-server.exe").exists():
        print("llama-server schon vorhanden")
        return
    VENDOR.mkdir(exist_ok=True)
    zip_path = VENDOR / f"llama-{LLAMA_BUILD}-{flavor}.zip"
    print(f"Lade llama.cpp {LLAMA_BUILD} ({flavor}) …")
    download(LLAMA_URL.format(b=LLAMA_BUILD, flavor=flavor), zip_path)
    shutil.rmtree(target, ignore_errors=True)
    with zipfile.ZipFile(zip_path) as z:
        z.extractall(target)
    # Manche Archive haben einen Unterordner: Inhalt nach oben holen
    exe = next(target.rglob("llama-server.exe"))
    if exe.parent != target:
        for p in exe.parent.iterdir():
            shutil.move(str(p), target / p.name)
    zip_path.unlink()
    print("llama-server bereit:", target / "llama-server.exe")


def fetch_model() -> None:
    dest = VENDOR / "models" / MODEL_NAME
    if dest.exists():
        print("Modell schon vorhanden")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    print(f"Lade Modell {MODEL_NAME} …")
    download(MODEL_URL, dest)
    print("Modell bereit:", dest, "sha256", sha256(dest))


def fetch_tessdata() -> None:
    dest = VENDOR / "tesseract" / "tessdata" / "deu.traineddata"
    if dest.exists() and sha256(dest) == TESSDATA_SHA256:
        print("Sprachpaket schon vorhanden")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    print("Lade Sprachpaket Deutsch …")
    download(TESSDATA_URL, dest)
    if sha256(dest) != TESSDATA_SHA256:
        dest.unlink()
        raise SystemExit("Sprachpaket: Prüfsumme stimmt nicht")
    print("Sprachpaket bereit:", dest)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cpu", action="store_true", help="CPU-Build statt Vulkan")
    args = ap.parse_args()
    fetch_llama("cpu" if args.cpu else "vulkan")
    fetch_model()
    fetch_tessdata()


if __name__ == "__main__":
    sys.exit(main())
