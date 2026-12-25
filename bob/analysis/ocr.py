"""Texterkennung für Seiten ohne Textebene.

Der Plustek-Scanner (DocAction, ABBYY) liefert schon eine Textebene, darum ist das nur der
Rückfall für Bilder und PDFs ohne Text. Genutzt wird die in PyMuPDF eingebaute Tesseract-
Bibliothek mit dem Sprachpaket 'deu' (vendor/tesseract/tessdata, im Installer enthalten);
ein installiertes Tesseract wird auch gefunden.

Ergebnis ist eine unsichtbare Textebene auf der Seite (wie bei durchsuchbaren Scanner-PDFs).
Liegt eine Seite gedreht im Scan, wird die Leserichtung durch Ausprobieren gefunden und der
Text in dieser Richtung eingesetzt; die normale Drehungserkennung schlägt dann die passende
Drehung für die Ablage vor.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
from functools import lru_cache
from pathlib import Path

import pymupdf

log = logging.getLogger(__name__)

DPI = 300
GOOD_ENOUGH = 0.6          # Anteil "echter" Wörter, ab dem keine weitere Drehung probiert wird
MIN_QUALITY = 0.25         # darunter gilt die Erkennung als gescheitert

RE_WORD = re.compile(r"[(\"„]?[A-Za-zÄÖÜäöüß][a-zäöüß]{2,}[-.,:;!?)\"“]?|[(]?\d[\d.,/:-]*[)%€]?|[A-ZÄÖÜ]{2,}[.,:]?")


def _vendor() -> Path:
    base = os.environ.get("BOB_VENDOR_DIR") or Path(__file__).resolve().parents[2] / "vendor"
    return Path(base) / "tesseract"


@lru_cache(maxsize=1)
def _tessdata() -> str | None:
    candidates = []
    if os.environ.get("TESSDATA_PREFIX"):
        candidates.append(Path(os.environ["TESSDATA_PREFIX"]))
    candidates.append(_vendor() / "tessdata")
    exe = shutil.which("tesseract")
    if exe:
        candidates.append(Path(exe).parent / "tessdata")
    for c in candidates:
        if (c / "deu.traineddata").exists():
            return str(c)
    return None


def available() -> bool:
    return _tessdata() is not None


def reset_cache() -> None:
    _tessdata.cache_clear()


def quality(words: list[str]) -> float:
    """Anteil der Zeichen in plausiblen Wörtern/Zahlen; Erkennung auf dem Kopf liefert Zeichensalat."""
    total = sum(len(w) for w in words)
    if total == 0:
        return 0.0
    good = sum(len(w) for w in words if RE_WORD.fullmatch(w))
    return good / total


def _read(page: pymupdf.Page, tessdata: str) -> list[tuple[float, float, float, float, str]]:
    """Seite so, wie sie gerade angezeigt wird, erkennen. Koordinaten in Anzeige-Punkten."""
    pix = page.get_pixmap(dpi=DPI, colorspace=pymupdf.csRGB, alpha=False)  # Graustufen liefert keinen Text
    pix.set_dpi(DPI, DPI)
    pdf = pix.pdfocr_tobytes(language="deu", tessdata=tessdata)
    with pymupdf.open("pdf", pdf) as ocr_doc:
        return [tuple(w[:5]) for w in ocr_doc[0].get_text("words")]


def apply(page: pymupdf.Page) -> bool:
    """Text erkennen und unsichtbar auf die Seite legen. True, wenn Text gefunden wurde."""
    tessdata = _tessdata()
    if not tessdata:
        return False
    original = page.rotation
    best: tuple[float, int, list] = (0.0, 0, [])
    try:
        for extra in (0, 180, 90, 270):
            page.set_rotation((original + extra) % 360)
            words = _read(page, tessdata)
            q = quality([w[4] for w in words])
            if q > best[0]:
                best = (q, extra, words)
            if q >= GOOD_ENOUGH:
                break
        q, extra, words = best
        if q < MIN_QUALITY or not words:
            return False
        page.set_rotation((original + extra) % 360)
        _overlay(page, words)
        return True
    except Exception:  # noqa: BLE001 – OCR ist Zusatz, Analyse läuft ohne weiter
        log.exception("Texterkennung fehlgeschlagen (Seite %s)", page.number + 1)
        return False
    finally:
        page.set_rotation(original)


def _overlay(page: pymupdf.Page, words: list[tuple[float, float, float, float, str]]) -> None:
    """Wörter unsichtbar einsetzen (render_mode 3), in Leserichtung der aktuellen Anzeige."""
    font = pymupdf.Font("helv")
    m = page.derotation_matrix
    shape = page.new_shape()
    for x0, y0, x1, y1, text in words:
        unit = font.text_length(text, 1)
        h = y1 - y0
        if unit <= 0 or h <= 0:
            continue
        size = max(3.0, min((x1 - x0) / unit, h * 1.6))
        origin = pymupdf.Point(x0, y1 - 0.2 * h) * m
        shape.insert_text(origin, text, fontsize=size, fontname="helv", render_mode=3, rotate=page.rotation)
    shape.commit()
