"""Felder eines Dokuments erkennen. Meilenstein 1: Dokumentdatum."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from bob.analysis.pages import PageInfo

MONTHS = {
    "januar": 1, "jan": 1, "februar": 2, "feb": 2, "märz": 3, "maerz": 3, "mär": 3, "mrz": 3,
    "april": 4, "apr": 4, "mai": 5, "juni": 6, "jun": 6, "juli": 7, "jul": 7, "august": 8,
    "aug": 8, "september": 9, "sep": 9, "sept": 9, "oktober": 10, "okt": 10, "november": 11,
    "nov": 11, "dezember": 12, "dez": 12,
}
RE_NUMERIC = re.compile(r"(?<![\d.])(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4}|\d{2})(?![\d])")
RE_TEXTUAL = re.compile(
    r"(?<!\d)(\d{1,2})\.\s*(" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")\.?\s+(\d{4})",
    re.I,
)
RE_PLACE_DEN = re.compile(r"[A-ZÄÖÜ][\wäöüß\-. ]+,\s*(den\s+)?$")
RE_DATE_LABEL = re.compile(r"\b(Datum|Rechnungsdatum|Belegdatum|Ausstellungsdatum|Druckdatum|Briefdatum|erstellt am|ausgestellt am|übermittelt am|gedruckt am|Stand)\b\s*:?\s*$", re.I)
RE_BAD_CONTEXT = re.compile(r"(geb\.|geboren|Geburt|gültig\s+bis|fällig|Fälligkeit|Zeitraum|vom\s*$|bis\s*$|ab\s*$|zum\s*$|seit\s*$)", re.I)


@dataclass
class DateCandidate:
    value: date
    score: float
    page: int
    text: str


def _year(y: str) -> int:
    v = int(y)
    if len(y) == 2:
        v += 2000 if v <= 69 else 1900
    return v


def date_candidates(page: PageInfo, today: date | None = None) -> list[DateCandidate]:
    today = today or date.today()
    w, h = page.width, page.height
    out: list[DateCandidate] = []
    lines = page.lines
    for idx, (x0, y0, x1, y1, _size, text) in enumerate(lines):
        found: list[tuple[re.Match, date]] = []
        for m in RE_NUMERIC.finditer(text):
            try:
                found.append((m, date(_year(m.group(3)), int(m.group(2)), int(m.group(1)))))
            except ValueError:
                pass
        for m in RE_TEXTUAL.finditer(text):
            try:
                found.append((m, date(int(m.group(3)), MONTHS[m.group(2).lower().rstrip(".")], int(m.group(1)))))
            except (ValueError, KeyError):
                pass
        for m, d in found:
            if d > today or d.year < 1950:
                continue
            before = text[: m.start()]
            after = text[m.end():]
            score = 0.0
            # Zeiträume ("01.01.2024 bis 31.03.2024", "01.08.-31.10.")
            if re.match(r"\s*(-|–|bis)\s*\d", after) or re.search(r"\d\s*(-|–|bis)\s*$", before):
                score -= 4
            if RE_PLACE_DEN.search(before) or re.search(r",\s*den\s*$", before):
                score += 6  # "Koblenz, den 29.11.2021"
            if RE_DATE_LABEL.search(before) or _label_left(lines, idx):
                score += 4  # "Datum: 22.11.2021"
            if RE_BAD_CONTEXT.search(before) or _label_above_bad(lines, idx):
                score -= 8
            if x0 > w * 0.55 and y0 < h * 0.40:
                score += 3  # Infoblock oben rechts (DIN 5008)
            if y0 < h * 0.45:
                score += 1
            if before.strip() == "" and after.strip() == "":
                score += 0.5  # Datum steht allein
            out.append(DateCandidate(d, score, page.index, text))
    return out


def _label_left(lines, idx: int) -> bool:
    """Beschriftung 'Datum:' links auf gleicher Höhe (Formulare mit getrennten Spalten)."""
    x0, y0 = lines[idx][0], lines[idx][1]
    for l in lines:
        if l is lines[idx]:
            continue
        if abs(l[1] - y0) < 4 and l[2] <= x0 + 2 and RE_DATE_LABEL.search(l[5]):
            return True
    return False


def _label_above_bad(lines, idx: int) -> bool:
    """Spaltenüberschrift wie 'Geburtsdatum' direkt über dem Datum."""
    x0, y0, x1 = lines[idx][0], lines[idx][1], lines[idx][2]
    for l in lines:
        if 0 < y0 - l[1] < 30 and l[0] < x1 and l[2] > x0 and re.search(r"Geburt|geb\.", l[5], re.I):
            return True
    return False


def document_date(pages: list[PageInfo], today: date | None = None) -> tuple[date | None, float]:
    """Bestes Dokumentdatum und sein Wert. Erste Seite zählt stärker."""
    best: DateCandidate | None = None
    for n, p in enumerate(pages):
        for c in date_candidates(p, today):
            if n > 0:
                c.score -= 2
            if best is None or c.score > best.score:
                best = c
    if best is None:
        return None, 0.0
    return best.value, best.score
