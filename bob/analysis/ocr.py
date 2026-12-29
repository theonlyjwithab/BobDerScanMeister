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
from statistics import median

import pymupdf

log = logging.getLogger(__name__)

DPI = 300
GOOD_ENOUGH = 0.6          # Anteil "echter" Wörter, ab dem keine weitere Drehung probiert wird
MIN_QUALITY = 0.25         # darunter gilt die Erkennung als gescheitert
FONT_NAME = "bobocr"
MAX_GAP = 2.5              # Lücke in Zeilenhöhen, bis zu der Wörter eine Zeile bleiben; darüber sind es Spalten
MAX_SLOPE = 0.05           # schiefer liegt kein Scan, dann ist die Zeile falsch gemessen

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


def _read(page: pymupdf.Page, tessdata: str) -> list[tuple]:
    """Seite so, wie sie gerade angezeigt wird, erkennen.

    Wörter als (x0, y0, x1, y1, Text, Block) in Lesereihenfolge, Koordinaten in Anzeige-Punkten.
    """
    pix = page.get_pixmap(dpi=DPI, colorspace=pymupdf.csRGB, alpha=False)  # Graustufen liefert keinen Text
    pix.set_dpi(DPI, DPI)
    pdf = pix.pdfocr_tobytes(language="deu", tessdata=tessdata)
    with pymupdf.open("pdf", pdf) as ocr_doc:
        return [tuple(w[:6]) for w in ocr_doc[0].get_text("words")]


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


def _overlay(page: pymupdf.Page, words: list[tuple]) -> None:
    """Wörter unsichtbar einsetzen (render_mode 3), in Leserichtung der aktuellen Anzeige.

    Eine erkannte Zeile bekommt eine gemeinsame Schriftgröße und Grundlinie, und jedes Wort wird
    auf seine Breite im Scan gestreckt. Sonst zerfällt sie beim Auslesen in Bruchstücke, und
    "erstellt am 05.08.2022" oder "Seite 1 von 2" ist nicht mehr als Ganzes zu finden.
    """
    font = _font()
    page.insert_font(fontname=FONT_NAME, fontbuffer=font.buffer)  # die eingebauten PDF-Schriften können kein €
    m = page.derotation_matrix
    upright = page.rotation % 180 == 0
    shape = page.new_shape()
    words = [w for w in words if w[2] > w[0] and w[3] > w[1] and font.text_length(w[4], 1) > 0]
    for line in _rows(words):
        height = median(w[3] - w[1] for w in line)
        natural = sum(font.text_length(w[4], 1) for w in line)
        size = max(3.0, min(sum(w[2] - w[0] for w in line) / natural, height * 1.6))
        baseline = _baseline(line)
        for x0, x1, text in _pieces(line, size):
            origin = pymupdf.Point(x0, baseline(x0)) * m
            stretch = (x1 - x0) / font.text_length(text, size)
            morph = pymupdf.Matrix(stretch, 1) if upright else pymupdf.Matrix(1, stretch)
            shape.insert_text(origin, text, fontsize=size, fontname=FONT_NAME, render_mode=3,
                              rotate=page.rotation, morph=(origin, morph))
    shape.commit()


@lru_cache(maxsize=1)
def _font() -> pymupdf.Font:
    return pymupdf.Font("helv")


def _rows(words: list[tuple]) -> list[list[tuple]]:
    """Wörter zu Zeilen zusammenfassen: nebeneinander, gleicher Block, keine Spaltenlücke dazwischen."""
    rows: list[list[tuple]] = []
    for w in words:
        last = rows[-1][-1] if rows else None
        if last and last[5] == w[5] and w[0] > last[0]:
            height = min(last[3] - last[1], w[3] - w[1])
            level = abs((last[1] + last[3]) - (w[1] + w[3])) / 2 < height * 0.5
            if level and w[0] - last[2] < height * MAX_GAP:
                rows[-1].append(w)
                continue
        rows.append([w])
    return rows


def _pieces(line: list[tuple], size: float):
    """Wörter und die Leerzeichen dazwischen als (x0, x1, Text), lückenlos von links nach rechts."""
    for w, following in zip(line, [*line[1:], None]):
        x0, x1, text = w[0], w[2], w[4]
        if following is None:
            yield x0, x1, text
        elif following[0] - x1 > size * 0.1:
            yield x0, x1, text
            yield x1, following[0], " "
        else:  # zu eng gemessen: Leerzeichen geht vom Wort ab
            yield x0, following[0], text + " "


def _baseline(line: list[tuple]):
    """Grundlinie als Gerade durch die Wörter einer Zeile, denn Scans liegen oft etwas schief."""
    xs = [w[0] for w in line]
    ys = [w[3] - 0.2 * (w[3] - w[1]) for w in line]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    spread = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / spread if spread else 0.0
    slope = max(-MAX_SLOPE, min(MAX_SLOPE, slope))
    return lambda x: my + slope * (x - mx)
