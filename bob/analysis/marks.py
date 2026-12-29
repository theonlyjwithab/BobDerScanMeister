"""Datum wiederfinden, das der Nutzer im Scan markiert hat.

Gemerkt wird vor allem die Beschriftung ("erstellt am", "Datum"), die links neben oder über dem Datum
steht. Die Stelle auf der Seite hilft nur beim Auswählen, denn Scans verrutschen. Allein zählt sie nur,
wenn das Datum gar keine Beschriftung hat.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from datetime import date

from bob.analysis import fields
from bob.analysis.pages import PageInfo
from bob.rules import _ocr_key as text_key

Box = tuple[float, float, float, float]

LABEL_WORDS = 2         # so viele Wörter vor dem Datum merken ...
LABEL_KEY_MIN = 6       # ... und eins mehr, wenn sie kürzer sind; kürzere müssen genau stimmen
LABEL_SIMILAR = 0.8     # Lesefehler der Texterkennung ("ersteIlt arn")
LABEL_GAP = 0.35        # Beschriftung in eigener Spalte: höchstens so weit links (Anteil der Seitenbreite)
NEAR_X, NEAR_Y = 0.06, 0.03  # ohne Beschriftung: so weit darf das Datum verrutscht sein


@dataclass
class FoundDate:
    iso: str
    precision: str
    before: str      # Text davor bzw. darüber
    where: str       # "links", "oben" oder "" (keine Beschriftung)
    x: float         # linker Rand der Zeile und ihre Mitte, als Anteil der aufrechten Seite
    y: float
    page: int        # Position innerhalb des Dokuments


def _raw_size(page: PageInfo) -> tuple[float, float]:
    """Seitengröße im Koordinatensystem der Textzeilen (ohne die im PDF hinterlegte Drehung)."""
    return (page.height, page.width) if page.pdf_rotation % 180 else (page.width, page.height)


def upright(page: PageInfo, box: Box) -> Box:
    """Rechteck so drehen, dass der Text der Seite waagerecht steht."""
    w, h = _raw_size(page)
    x0, y0, x1, y1 = box
    return {90: (h - y1, x0, h - y0, x1), 180: (w - x1, h - y1, w - x0, h - y0),
            270: (y0, w - x1, y1, w - x0)}.get(page.rotation, box)


def _label_words(text: str) -> list[str]:
    """Letzte Wörter vor dem Datum, bis zur nächsten Zahl."""
    words: list[str] = []
    for w in reversed(text.split()):
        if re.search(r"\d", w):
            break
        if re.search(r"[^\W\d_]", w):
            words.insert(0, w)
        if len(words) >= LABEL_WORDS and len(text_key("".join(words))) >= LABEL_KEY_MIN or len(words) > LABEL_WORDS:
            break
    return words


def dates_on(page: PageInfo, position: int = 0) -> list[FoundDate]:
    """Alle Datumsangaben der Seite, jeweils mit dem Text links daneben oder darüber."""
    raw_w, raw_h = _raw_size(page)
    w, h = (raw_h, raw_w) if page.rotation % 180 else (raw_w, raw_h)
    lines = [(*upright(page, l[:4]), l[5]) for l in page.lines]
    out = []
    for i, (x0, y0, x1, y1, text) in enumerate(lines):
        for m, d, precision in fields.find_dates(text, any_number=True):
            before, where = text[: m.start()], "links"
            if not _label_words(before):
                before, where = _neighbour(lines, i, w) if not before.strip() else ("", "")
            out.append(FoundDate(fields.iso(d, precision), precision, before, where,
                                 round(x0 / w, 3), round((y0 + y1) / 2 / h, 3), position))
    return out


def _neighbour(lines: list, i: int, width: float) -> tuple[str, str]:
    x0, y0, x1, y1, _text = lines[i]
    height = y1 - y0
    left = [l for l in lines if l[2] <= x0 + 2 and x0 - l[2] < width * LABEL_GAP
            and abs((l[1] + l[3]) - (y0 + y1)) < height and _label_words(l[4])]
    if left:
        return max(left, key=lambda l: l[2])[4], "links"
    above = [l for l in lines if l[0] < x1 and l[2] > x0 and 0 < y0 - l[1] < height * 2.5
             and len(l[4].split()) <= 4 and _label_words(l[4])]
    if above:
        return max(above, key=lambda l: l[1])[4], "oben"
    return "", ""


def read_box(text: str) -> list[tuple[str, str]]:
    """Datumsangaben (Wert, Genauigkeit) im markierten Text; ein volles Datum geht vor."""
    found = list(dict.fromkeys((fields.iso(d, p), p) for _m, d, p in fields.find_dates(text, any_number=True)))
    return [f for f in found if f[1] == "tag"] or found


def make_rule(page: PageInfo, position: int, value: str, box: Box) -> tuple[str, dict | None]:
    """Regel zum markierten Datum. Liefert den Wert (vollständig, auch wenn nur ein Teil markiert war)
    und die Regel; None, wenn das Datum so nicht wiederzufinden wäre."""
    raw_w, raw_h = _raw_size(page)
    w, h = (raw_h, raw_w) if page.rotation % 180 else (raw_w, raw_h)
    x0, y0, x1, y1 = upright(page, box)
    near = [f for f in dates_on(page, position)
            if f.iso.startswith(value) and y0 / h - 0.01 <= f.y <= y1 / h + 0.01]
    if not near:
        return value, None
    f = min(near, key=lambda f: (abs(f.y - (y0 + y1) / 2 / h), abs(f.x - x0 / w)))
    return f.iso, {"label": " ".join(_label_words(f.before)), "where": f.where, "precision": f.precision,
                   "x": f.x, "y": f.y, "page": position}


def _label_fits(label: str, before: str) -> bool:
    want = text_key(label)
    have = text_key(" ".join(before.split()[-len(label.split()):]))
    if want == have:
        return True
    return len(want) >= LABEL_KEY_MIN and difflib.SequenceMatcher(None, want, have).ratio() >= LABEL_SIMILAR


def find(pages: list[PageInfo], rule: dict | None, today: date | None = None) -> FoundDate | None:
    """Datum nach einer gelernten Regel suchen. None: hier passt sie nicht, dann gelten die festen Regeln."""
    if not rule:
        return None
    limit = (today or date.today()).isoformat()
    found = [f for n, p in enumerate(pages) for f in dates_on(p, n)
             if f.precision == rule["precision"] and f.iso <= limit]
    if rule["label"]:
        found = [f for f in found if _label_fits(rule["label"], f.before)]
    else:
        found = [f for f in found if f.page == rule["page"]
                 and abs(f.x - rule["x"]) <= NEAR_X and abs(f.y - rule["y"]) <= NEAR_Y]
    return min(found, default=None, key=lambda f: (
        abs(f.page - rule["page"]), abs(f.x - rule["x"]) + abs(f.y - rule["y"])))


def describe(rule: dict) -> str:
    if not rule["label"]:
        return "steht an der markierten Stelle"
    return f"steht {'unter' if rule['where'] == 'oben' else 'nach'} „{rule['label']}“"
