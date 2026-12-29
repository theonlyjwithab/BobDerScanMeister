"""Analyse einzelner Seiten: Text, Drehung, Leerseite, Randstempel, Seitenzahl, Briefmerkmale."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

import numpy as np
import pymupdf

from bob.analysis import ocr

# Ein Zeilen-Eintrag: x0, y0, x1, y1, Schriftgröße, Text
Line = tuple[float, float, float, float, float, str]

RE_PAGENUM = [
    re.compile(r"\b(?:Seite|Blatt|Page)\s*(\d{1,3})\s*(?:von|/|aus|of)\s*(\d{1,3})\b", re.I),
    re.compile(r"^\s*(\d{1,3})\s*(?:von|/)\s*(\d{1,3})\s*$", re.I),
]
RE_PAGENUM_SINGLE = [
    re.compile(r"^\s*(?:Seite|Blatt)\s*(\d{1,3})\s*$", re.I),
    re.compile(r"^\s*[-–]\s*(\d{1,3})\s*[-–]\s*$"),
]
RE_SALUTATION = re.compile(r"^(Frau|Herrn?|Firma|Familie|Eheleute|Fam\.)\b")
RE_PLZ_LINE = re.compile(r"^(D-)?\d{5}\s+[A-ZÄÖÜ][\wäöüß\-. ]+")
RE_CLOSING = re.compile(
    r"(mit\s+freundlichen\s+gr[üu](ß|ss)en|freundliche\s+gr[üu](ß|ss)e|hochachtungsvoll|"
    r"(viele|beste|herzliche)\s+gr[üu](ß|ss)e)",
    re.I,
)
RE_DIGITS = re.compile(r"^\d{3,7}$")


@dataclass
class PageInfo:
    index: int
    width: float
    height: float
    text: str = ""
    lines: list[Line] = field(default_factory=list)
    has_text: bool = False
    ocr_done: bool = False
    ink: float = 0.0
    blank: bool = False
    rotation: int = 0          # vorgeschlagene Drehung (im Uhrzeigersinn) für die Ablage
    stamp: int | None = None   # fortlaufende Randnummer (Stempel)
    pagenum: tuple[int, int | None] | None = None  # (Seite, von)
    address: bool = False      # Anschriftenfeld erkannt
    closing: bool = False      # Grußformel erkannt
    pdf_rotation: int = 0      # im PDF hinterlegte Drehung; die Koordinaten der Zeilen sind ohne sie

    def to_dict(self) -> dict:
        d = asdict(self)
        d["lines"] = [list(l) for l in self.lines]
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "PageInfo":
        d = dict(d)
        d["lines"] = [tuple(l) for l in d.get("lines", [])]
        if d.get("pagenum") is not None:
            d["pagenum"] = tuple(d["pagenum"])
        return cls(**d)


def analyze_document(doc: pymupdf.Document, blank_ink_ratio: float, blank_margin: float) -> list[PageInfo]:
    return [analyze_page(doc[i], i, blank_ink_ratio, blank_margin) for i in range(doc.page_count)]


def analyze_page(page: pymupdf.Page, index: int, blank_ink_ratio: float, blank_margin: float) -> PageInfo:
    rect = page.rect
    info = PageInfo(index=index, width=rect.width, height=rect.height, pdf_rotation=page.rotation)

    info.ink = ink_ratio(page, blank_margin)
    if not page.get_text("text").strip() and info.ink >= blank_ink_ratio and ocr.available():
        # legt eine unsichtbare Textebene auf die Seite (im geöffneten Dokument, nicht in der Datei)
        info.ocr_done = ocr.apply(page)

    raw = page.get_text("dict")
    lines: list[Line] = []
    dir_weight: dict[tuple[int, int], int] = {}
    for block in raw.get("blocks", []):
        for line in block.get("lines", []):
            spans = line.get("spans", [])
            text = " ".join(s["text"].strip() for s in spans if s["text"].strip())
            text = re.sub(r"\s+", " ", text).strip()
            if not text:
                continue
            size = max((s.get("size", 0) for s in spans), default=0)
            x0, y0, x1, y1 = line["bbox"]
            lines.append((round(x0, 1), round(y0, 1), round(x1, 1), round(y1, 1), round(size, 1), text))
            d = (round(line["dir"][0]), round(line["dir"][1]))
            dir_weight[d] = dir_weight.get(d, 0) + len(text)
    lines.sort(key=lambda l: (round(l[1] / 4), l[0]))
    info.lines = lines
    info.text = "\n".join(l[5] for l in lines)

    info.stamp = find_stamp(lines, rect.width, rect.height)
    content_chars = sum(len(l[5]) for l in lines if not _in_margin(l, rect.width, rect.height, blank_margin))
    info.has_text = content_chars > 0
    # Leer = kaum Tinte im Innenbereich und praktisch kein Text dort.
    info.blank = info.ink < blank_ink_ratio and content_chars < 8

    info.rotation = suggest_rotation(dir_weight)
    info.pagenum = find_pagenum(lines, rect.height)
    info.address = find_address(lines, rect.width, rect.height)
    info.closing = any(RE_CLOSING.search(l[5]) for l in lines)
    return info


def ink_ratio(page: pymupdf.Page, margin: float) -> float:
    """Anteil dunkler Pixel im Innenbereich der Seite (Rand wird ignoriert)."""
    pix = page.get_pixmap(dpi=72, colorspace=pymupdf.csGRAY, alpha=False)
    arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[:, : pix.width]
    mx, my = int(pix.width * margin), int(pix.height * margin)
    inner = arr[my : pix.height - my, mx : pix.width - mx]
    if inner.size == 0:
        return 0.0
    return float((inner < 160).mean())


def _in_margin(l: Line, w: float, h: float, margin: float) -> bool:
    x0, y0, x1, y1 = l[:4]
    mx, my = w * margin, h * margin
    return x1 < mx or x0 > w - mx or y1 < my or y0 > h - my


def find_stamp(lines: list[Line], w: float, h: float) -> int | None:
    """Fortlaufende Nummer am Seitenrand (z. B. Archiv-Stempel)."""
    for x0, y0, x1, y1, _size, text in lines:
        t = text.replace(" ", "")
        if not RE_DIGITS.match(t):
            continue
        if x1 < 45 or x0 > w - 45 or y1 < 30 or y0 > h - 30:
            return int(t)
    return None


def suggest_rotation(dir_weight: dict[tuple[int, int], int]) -> int:
    total = sum(dir_weight.values())
    if total < 20:
        return 0
    d, weight = max(dir_weight.items(), key=lambda kv: kv[1])
    if weight / total < 0.6:
        return 0
    # Textrichtung -> Drehung, die die Seite lesbar macht
    return {(1, 0): 0, (-1, 0): 180, (0, -1): 90, (0, 1): 270}.get(d, 0)


def find_pagenum(lines: list[Line], h: float) -> tuple[int, int | None] | None:
    for l in lines:
        text = l[5]
        for rx in RE_PAGENUM:
            m = rx.search(text)
            if m and (rx is RE_PAGENUM[0] or l[1] < h * 0.12 or l[1] > h * 0.88):
                n, total = int(m.group(1)), int(m.group(2))
                if 1 <= n <= total <= 200:
                    return (n, total)
    for l in lines:
        if l[1] < h * 0.12 or l[1] > h * 0.88:
            for rx in RE_PAGENUM_SINGLE:
                m = rx.match(l[5])
                if m and 1 <= int(m.group(1)) <= 200:
                    return (int(m.group(1)), None)
    return None


def find_address(lines: list[Line], w: float, h: float) -> bool:
    """Anschriftenfeld (DIN 5008): Anrede/Name und darunter eine Zeile 'PLZ Ort', oben links."""
    zone = [l for l in lines if h * 0.08 < l[1] < h * 0.40 and l[0] < w * 0.55]
    for i, l in enumerate(zone):
        if RE_SALUTATION.match(l[5]):
            for later in zone[i + 1 : i + 12]:
                if later[1] - l[1] > 90:
                    break
                if abs(later[0] - l[0]) < 25 and RE_PLZ_LINE.match(later[5]):
                    return True
    return False
