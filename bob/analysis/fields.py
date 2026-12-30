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
RE_NUMERIC = re.compile(r"(?<![\d.])(\d{1,2})\s?\.\s?(\d{1,2})\s?\.\s?(\d{4}|\d{2})(?![\d])")
RE_TEXTUAL = re.compile(
    r"(?<!\d)(\d{1,2})\.\s*(" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")\.?\s+(\d{4})",
    re.I,
)
# Nur Monat und Jahr ("02/2023", "03.2026", "März 2026"); nicht Teil von "14/02/2023" oder "4711-02/2023"
RE_MONTH_YEAR = re.compile(r"(?<![\w./\-])(0?[1-9]|1[0-2])\s?[/.]\s?((?:19|20)\d{2})(?![\w/]|[.,\-]\d)")
RE_MONTH_NAME = re.compile(
    r"(?<![\wäöüß])(" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")\.?\s+((?:19|20)\d{2})(?!\w)", re.I)
# Nur eine Jahreszahl: am Ende einer kurzen Zeile ("2026", "Jahresabrechnung 2026")
RE_YEAR = re.compile(r"(?<![\w./,\-])((?:19|20)\d{2})\s*$")
YEAR_LINE_WORDS = 5
# Davor stehend heißt die Zahl etwas anderes: laufende Nummer oder Ausgabe des Vordrucks ...
RE_NOT_A_MONTH = re.compile(
    r"(\bNr\.?|nummer|auszug|\bNo\.?|Zeichen|Stand|Version|Ausgabe|Auflage|Formular|Vordruck|Seite|§)\s*:?\s*$", re.I)
# ... oder Adresse, Telefon, Betrag, Gründungsjahr
RE_NOT_A_YEAR = re.compile(
    r"(\d|\+|Postfach|str\.|straße|strasse|weg|platz|allee|\bTel\w*\.?|\bFax|\bPLZ|\bHR[AB]|\bEUR|€|©|Copyright|gegründet|Gesetz)"
    r"\s*:?\s*$", re.I)
RE_PLACE_DEN = re.compile(r"[A-ZÄÖÜ][\wäöüß\-. ]+,\s*(den\s+)?$")
RE_DATE_LABEL = re.compile(r"\b(Datum|Rechnungsdatum|Belegdatum|Ausstellungsdatum|Druckdatum|Briefdatum|erstellt am|ausgestellt am|übermittelt am|gedruckt am|Stand)\b\s*:?\s*$", re.I)
RE_BAD_CONTEXT = re.compile(r"(geb\.|geboren|Geburt|gültig\s+bis|fällig|Fälligkeit|Zeitraum|vom\s*$|bis\s*$|ab\s*$|zum\s*$|seit\s*$)", re.I)


MIN_SCORE = 1.0      # darunter gilt ein Datum nicht als Dokumentdatum
SURE_SCORE = 1.5     # darunter steht ein volles Datum nur irgendwo im Text: bitte prüfen
RIVAL_MARGIN = 1.0   # so knapp dahinter macht ein anderes Datum die Wahl unsicher
MONTH_PENALTY = 2.0  # so viel deutlicher muss "02/2023" dastehen, um ein volles Datum zu schlagen


@dataclass
class DateCandidate:
    value: date
    score: float
    page: int
    text: str
    precision: str = "tag"  # "monat" oder "jahr": mehr steht nicht da, value ist dann der erste Tag davon
    unsure: bool = False    # von best_date gesetzt: schwacher Fund oder ein anderes Datum liegt fast gleichauf

    @property
    def iso(self) -> str:
        """So genau wie gelesen: 2026-03-14, 2026-03 oder 2026."""
        return iso(self.value, self.precision)


def iso(value: date, precision: str) -> str:
    return value.isoformat()[:{"tag": 10, "monat": 7, "jahr": 4}[precision]]


def _year(y: str) -> int:
    v = int(y)
    if len(y) == 2:
        v += 2000 if v <= 69 else 1900
    return v


def find_dates(text: str, left: str = "", any_number: bool = False) -> list[tuple[re.Match, date, str]]:
    """Alle Datumsangaben einer Zeile mit ihrer Genauigkeit.

    left: Text links daneben auf gleicher Höhe. any_number: auch Angaben wie "Nr. 02/2023" liefern.
    """
    found: list[tuple[re.Match, date, str]] = []
    for m in RE_NUMERIC.finditer(text):
        try:
            found.append((m, date(_year(m.group(3)), int(m.group(2)), int(m.group(1))), "tag"))
        except ValueError:
            pass
    for m in RE_TEXTUAL.finditer(text):
        try:
            found.append((m, date(int(m.group(3)), MONTHS[m.group(2).lower().rstrip(".")], int(m.group(1))), "tag"))
        except (ValueError, KeyError):
            pass
    return found + _partial_dates(text, [m.span() for m, *_ in found], left, any_number)


def date_candidates(page: PageInfo, today: date | None = None) -> list[DateCandidate]:
    today = today or date.today()
    w, h = page.width, page.height
    out: list[DateCandidate] = []
    lines = page.lines
    for idx, (x0, y0, x1, y1, _size, text) in enumerate(lines):
        for m, d, precision in find_dates(text, _text_left(lines, idx)):
            if precision != "tag" and y0 >= h * 0.88:
                continue  # Fußzeile: meist Stand des Vordrucks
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
            out.append(DateCandidate(d, score, page.index, text, precision))
    return out


def _text_left(lines, idx: int) -> str:
    """Nächster Text links auf gleicher Höhe ("Nr." mit Abstand vor "1/2022")."""
    x0, y0 = lines[idx][0], lines[idx][1]
    left = [l for l in lines if l is not lines[idx] and abs(l[1] - y0) < 4 and l[2] <= x0 + 2]
    return max(left, key=lambda l: l[2])[5] if left else ""


def _partial_dates(text: str, full: list[tuple[int, int]], left: str = "",
                   any_number: bool = False) -> list[tuple[re.Match, date, str]]:
    """Monat mit Jahr oder nur Jahr, soweit nicht Teil eines vollen Datums (full: dessen Positionen)."""
    out: list[tuple[re.Match, date, str]] = []
    taken = list(full)

    def before(m: re.Match) -> str:
        return text[: m.start()] if text[: m.start()].strip() else left

    def free(m: re.Match) -> bool:
        return not any(m.start() < end and start < m.end() for start, end in taken)

    for regex in (RE_MONTH_YEAR, RE_MONTH_NAME):
        for m in regex.finditer(text):
            if not free(m):
                continue
            taken.append(m.span())
            if any_number or not RE_NOT_A_MONTH.search(before(m)):
                month = MONTHS.get(m.group(1).lower()) or int(m.group(1))
                out.append((m, date(int(m.group(2)), month, 1), "monat"))
    m = RE_YEAR.search(text)
    if m and free(m) and (any_number or len(text.split()) <= YEAR_LINE_WORDS):
        if any_number or not (RE_NOT_A_MONTH.search(before(m)) or RE_NOT_A_YEAR.search(before(m))):
            out.append((m, date(int(m.group(1)), 1, 1), "jahr"))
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


def best_date(pages: list[PageInfo], today: date | None = None) -> DateCandidate | None:
    """Bestes Dokumentdatum. Erste Seite zählt stärker, ein volles Datum mehr als Monat und Jahr,
    eine bloße Jahreszahl zählt nur, wenn sonst nichts dasteht."""
    best: dict[str, DateCandidate] = {}
    seen: list[DateCandidate] = []
    for n, p in enumerate(pages):
        for c in date_candidates(p, today):
            if n > 0:
                c.score -= 2
            seen.append(c)
            if c.precision not in best or c.score > best[c.precision].score:
                best[c.precision] = c
    full, month, year = (best.get(k) for k in ("tag", "monat", "jahr"))
    month_score = month.score if month else 0.0
    if full is not None and full.score >= max(MIN_SCORE, month_score - MONTH_PENALTY):
        full.unsure = full.score < SURE_SCORE or _has_rival(full, seen)
        return full
    for c in (month, year):
        if c is not None and c.score >= 0:
            c.unsure = c.precision == "jahr" or c.score < MIN_SCORE or _has_rival(c, seen)
            c.score = max(c.score, MIN_SCORE)  # besser als das Scan-Datum
            return c
    return full


def _has_rival(chosen: DateCandidate, seen: list[DateCandidate]) -> bool:
    """Steht ein anderes Datum fast genauso deutlich da? Bloße Jahreszahlen zählen nicht."""
    def weight(c: DateCandidate) -> float:
        return c.score - (MONTH_PENALTY if c.precision == "monat" else 0)

    return any(
        c.precision != "jahr" and c.score >= MIN_SCORE and weight(c) > weight(chosen) - RIVAL_MARGIN
        and not c.iso.startswith(chosen.iso) and not chosen.iso.startswith(c.iso)
        for c in seen)


def document_date(pages: list[PageInfo], today: date | None = None) -> tuple[date | None, float]:
    """Wert und Punktzahl von best_date."""
    best = best_date(pages, today)
    return (best.value, best.score) if best else (None, 0.0)
