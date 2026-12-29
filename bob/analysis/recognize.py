"""Regelbasierte Erkennung von Absender, Dokumenttyp/Betreff und Kategorie.

Reihenfolge der Quellen (stärkste zuerst):
  Absender:  bekannter Absender aus dem Archiv im Text > Rücksendezeile > Briefkopf
  Kategorie: Ordner des bekannten Absenders im Archiv > Dokumenttyp > Stichwörter
  Betreff:   Dokumenttyp mit Vorlage > Kassenbon (teuerster Artikel) > Betreffzeile > Überschrift;
             nie der Absender selbst
Was hier unsicher bleibt, kann die lokale KI ergänzen.
"""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field

from bob.analysis.pages import RE_PLZ_LINE, RE_SALUTATION, Line, PageInfo
from bob.rules import extract_identifiers, only_sender

# --------------------------------------------------------------------------- Hilfen

RE_STREET = re.compile(
    r"\b[\wäöüßÄÖÜ.\-]*(str\.|straße|strasse|weg|platz|allee|ring|gasse|damm|ufer|chaussee|markt)\s*\d+\s*[a-z]?\b", re.I)
RE_POSTFACH = re.compile(r"\b(Postfach|Postf\.|PF)\s*\d[\d ]*", re.I)
RE_PLZ_INLINE = re.compile(r"\b(D-)?\d{5}\s+[A-ZÄÖÜ]")
RE_CONTACT = re.compile(r"(telefon|tel\.|fax|e-?mail|www\.|https?:|@|\.de\b|\.com\b|ust-?id|iban|bic|amtsgericht|hrb)", re.I)
RE_ONLY_NUMBERS = re.compile(r"^[\d\s/.\-]+$")
RE_SKIP_ABOVE_ADDRESS = re.compile(r"^(vertrauliche?\s+personalsache|persönlich|vertraulich|einschreiben|"
                                   r"rückschein|entgelt bezahlt|deutsche post|premiumadress|\W*)$", re.I)
SEPARATORS = re.compile(r"\s*[/|·•]\s*|\s*,\s+|\s+[-–]\s+|\s{3,}")
SMALL_WORDS = {"für", "und", "der", "die", "das", "des", "den", "dem", "von", "vom", "zu", "zur", "zum", "im",
               "am", "an", "auf", "mit", "bei", "in", "ohne", "über", "e.v.", "a.d."}


def tidy_name(name: str) -> str:
    """Absendernamen vereinheitlichen: Abkürzung in Klammern weg, GROSSBUCHSTABEN normal schreiben."""
    n = re.sub(r"\s+", " ", name).strip(" ,;:-–/|")
    without_abbr = re.sub(r"\s*\([A-ZÄÖÜ][\w&.\- ]{0,8}\)\s*$", "", n)
    if len(without_abbr.split()) >= 2:
        n = without_abbr
    letters = [c for c in n if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.8 and len(n) > 5:
        words = n.lower().split()
        n = " ".join(w if (i and w in SMALL_WORDS) else w[:1].upper() + w[1:] for i, w in enumerate(words))
    return n.strip()


def _strip_address(part: str) -> str:
    """Straße, Postfach und PLZ aus einem Namensteil entfernen (alles ab dem ersten Treffer)."""
    cut = len(part)
    for rx in (RE_STREET, RE_POSTFACH, RE_PLZ_INLINE):
        m = rx.search(part)
        if m:
            cut = min(cut, m.start())
    return part[:cut].strip(" ,;:-–")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9äöüß]+", " ", s.lower()).strip()


def heading_rows(page: PageInfo, top: float = 0.45) -> list[Line]:
    """Auffällige Zeilen: größere Schrift als üblich und im oberen Seitenteil."""
    sizes = [l[4] for l in page.lines if l[4] > 0]
    if not sizes:
        return []
    median = statistics.median(sizes)
    return [l for l in page.lines if l[1] < page.height * top and l[4] >= median * 1.15 and len(l[5]) > 3]


def heading_lines(page: PageInfo) -> list[str]:
    return [l[5] for l in heading_rows(page)]


# --------------------------------------------------------------------------- Absender

@dataclass
class Candidate:
    value: str
    score: float
    source: str


def return_line(page: PageInfo) -> str | None:
    """Rücksendezeile: kleine Zeile direkt über dem Anschriftenfeld, mit Ort/Straße/Trennzeichen."""
    w, h = page.width, page.height
    zone = [l for l in page.lines if h * 0.08 < l[1] < h * 0.40 and l[0] < w * 0.55]
    for l in zone:
        if not RE_SALUTATION.match(l[5]):
            continue
        # Zeilen derselben Spalte darüber, die nächste zuerst
        above = sorted((a for a in zone if 0 < l[1] - a[1] <= 75 and abs(a[0] - l[0]) <= 30
                        and not RE_ONLY_NUMBERS.match(a[5]) and not RE_SKIP_ABOVE_ADDRESS.match(a[5])),
                       key=lambda a: -a[1])
        # Am sichersten: Zeile mit PLZ oder Postfach (Abteilungs-/Aktenzeichenzeilen haben keine)
        for a in above:
            if RE_PLZ_INLINE.search(a[5]) or RE_POSTFACH.search(a[5]):
                return a[5]
        for a in above:
            if RE_STREET.search(a[5]) or SEPARATORS.search(a[5]):
                return a[5]
        return None
    return None


def name_from_return_line(text: str) -> str | None:
    first = SEPARATORS.split(text)[0]
    name = _strip_address(first)
    return name if len(name) >= 2 else None


def letterhead_blocks(page: PageInfo) -> list[str]:
    """Briefkopf: zusammenhängende Zeilen ganz oben (links oder rechts), ohne Anschrift/Kontakt."""
    h = page.height
    top = [l for l in page.lines if l[1] < h * 0.14]
    blocks: list[list] = []
    for l in top:
        for b in blocks:
            last = b[-1]
            if abs(last[0] - l[0]) < 12 and 0 <= l[1] - last[1] < max(last[4], 8) * 1.8:
                b.append(l)
                break
        else:
            blocks.append([l])
    result = []
    for b in blocks:
        parts = []
        for l in b:
            t = l[5]
            if RE_STREET.search(t) or RE_PLZ_INLINE.search(t) or RE_POSTFACH.search(t) or RE_CONTACT.search(t):
                break
            if RE_ONLY_NUMBERS.match(t) or re.match(r"^\d+\.\s", t):
                break  # Nummern, Formularfelder ("1. Bescheinigungszeitraum")
            parts.append(t)
            if len(parts) == 2 or not re.search(r"\b(für|und|der|des|&)$", t):
                break
        name = " ".join(parts).strip()
        if 3 <= len(name) and len(name.split()) <= 8 and not any(rx.search(name) for _, rx in DOC_TYPE_TITLES):
            result.append(name)
    return result


LEARNED_SCORE = 8.0  # Name aus Briefkopf/Rücksendezeile, für den es eine gelernte Regel gibt


def printed_senders(page: PageInfo) -> set[str]:
    """Namen (normalisiert), die im Briefkopf oder in der Rücksendezeile des Dokuments stehen."""
    rl = return_line(page)
    names = [name_from_return_line(rl) if rl else None, *letterhead_blocks(page)]
    return {_norm(tidy_name(n)) for n in names if n}


def sender_candidates(page: PageInfo, known: list[str]) -> list[Candidate]:
    cands: list[Candidate] = []
    text = _norm(page.text)
    header = _norm(" ".join(l[5] for l in page.lines if l[1] < page.height * 0.40))
    for k in known:
        nk = _norm(k)
        if len(nk) < 3:
            continue
        rx = re.compile(rf"\b{re.escape(nk)}\b")
        if rx.search(header):
            cands.append(Candidate(k, 10, "bekannter Absender"))
        elif rx.search(text):
            cands.append(Candidate(k, 7, "bekannter Absender"))
    rl = return_line(page)
    rl_name = name_from_return_line(rl) if rl else None
    if rl_name:
        abbreviation = len(rl_name) <= 5 and " " not in rl_name
        cands.append(Candidate(tidy_name(rl_name), 3 if abbreviation else 6, "Rücksendezeile"))
    for block in letterhead_blocks(page):
        score = 4.0
        if rl_name and (f"({rl_name})" in block or _norm(rl_name) == _norm(block)):
            score += 4  # Briefkopf mit der Abkürzung aus der Rücksendezeile: "… (KIT)"
        elif rl_name and _norm(rl_name) in _norm(block):
            score += 2
        cands.append(Candidate(tidy_name(block), score, "Briefkopf"))
    # gleiche Namen zusammenfassen
    merged: dict[str, Candidate] = {}
    for c in cands:
        key = _norm(c.value)
        if key in merged:
            merged[key].score += 1
        else:
            merged[key] = c
    return sorted(merged.values(), key=lambda c: -c.score)


# --------------------------------------------------------------------------- Dokumenttypen

@dataclass
class DocType:
    name: str
    title: re.Pattern
    subject: callable  # (match, text) -> str
    category: str | None = None


def _year_in(text: str) -> str | None:
    m = re.search(r"\b(19[5-9]\d|20[0-4]\d)\b", text)
    return m.group(1) if m else None


def _period(text: str) -> str | None:
    """Abrechnungsmonat als 'JJJJ-MM'."""
    m = re.search(r"(?:Monat/Zeitraum|Abrechnungsmonat|Abrechnungszeitraum|Monat)\s*:?\s*(\d{1,2})\s*/\s*(\d{4})", text)
    if m:
        return f"{m.group(2)}-{int(m.group(1)):02d}"
    months = "Januar|Februar|März|April|Mai|Juni|Juli|August|September|Oktober|November|Dezember"
    m = re.search(rf"\b({months})\s+(\d{{4}})\b", text)
    if m:
        idx = months.split("|").index(m.group(1)) + 1
        return f"{m.group(2)}-{idx:02d}"
    return None


def _subj_lstb(m, text):
    return f"Lohnsteuerbescheinigung {m.group(1)}"


def _subj_payslip(m, text):
    p = _period(text)
    return f"{m.group(1)} {p}" if p else m.group(1)


def _subj_sv(m, text):
    kind = re.search(r"\b(Anmeldung|Abmeldung|Jahresmeldung|Unterbrechungsmeldung|Sofortmeldung)\b", text)
    return f"SV-Meldung {kind.group(1)}" if kind else "SV-Meldebescheinigung"


def _subj_tax(m, text):
    year = m.group(1) if m.lastindex and m.group(1) else _year_in(text[m.end():m.end() + 200])
    kind = m.group(2) if m.lastindex and m.lastindex >= 2 and m.group(2) else "Steuer"
    return f"{kind}bescheid {year}" if year else f"{kind}bescheid"


def _subj_statement(m, text):
    nr = re.search(r"Kontoauszug\s*(?:Nr\.?|Nummer)?\s*(\d{1,3})\s*/\s*(\d{4})", text)
    if nr:
        return f"Kontoauszug {nr.group(2)}-{int(nr.group(1)):02d}"
    year = _year_in(text[m.end():m.end() + 300])
    return f"Kontoauszug {year}" if year else "Kontoauszug"


def _subj_invoice(m, text):
    word = m.group(1)
    nr = re.search(r"(?:Rechnungs-?\s?(?:nummer|nr\.?)|Rechnung\s+Nr\.?)\s*:?\s*([A-Z0-9][\w\-/]{2,20})", text, re.I)
    return f"{word} {nr.group(1)}" if nr else word


def _subj_word(m, text):
    return m.group(1)


DOC_TYPES: list[DocType] = [
    DocType("Lohnsteuerbescheinigung", re.compile(r"Lohnsteuerbescheinigung\s+f[üu]r\s+(\d{4})", re.I), _subj_lstb, "Arbeit"),
    DocType("Gehaltsabrechnung", re.compile(
        r"\b(Bezügemitteilung|Bezügeabrechnung|Gehaltsabrechnung|Entgeltabrechnung|Verdienstabrechnung|Lohnabrechnung)\b",
        re.I), _subj_payslip, "Arbeit"),
    DocType("SV-Meldung", re.compile(r"Meldebescheinigung\s+zur\s+Sozialversicherung", re.I), _subj_sv, "Arbeit"),
    DocType("Steuerbescheid", re.compile(
        r"Bescheid\s+f[üu]r\s+(\d{4})\s+über\s+(?:die\s+)?(Einkommensteuer|Umsatzsteuer|Gewerbesteuer)?", re.I),
        _subj_tax, "Finanzen"),
    DocType("Steuerbescheid", re.compile(r"\b()(Grundsteuer|Kraftfahrzeugsteuer|Einkommensteuer)bescheid\b", re.I),
            _subj_tax, "Finanzen"),
    DocType("Kontoauszug", re.compile(r"\bKontoauszug\b", re.I), _subj_statement, "Finanzen"),
    DocType("Renteninformation", re.compile(r"\b(Renteninformation|Rentenauskunft|Rentenbescheid)\b", re.I), _subj_word, "Finanzen"),
    DocType("Versicherungsschein", re.compile(r"\b(Versicherungsschein|Nachtrag zum Versicherungsschein|Beitragsrechnung)\b", re.I),
            _subj_word, "Finanzen"),
    DocType("AU-Bescheinigung", re.compile(r"\b(Arbeitsunfähigkeitsbescheinigung)\b", re.I), _subj_word, "Gesundheit"),
    DocType("Zeugnis", re.compile(r"\b(Arbeitszeugnis|Zwischenzeugnis)\b", re.I), _subj_word, "Arbeit"),
    DocType("Mahnung", re.compile(r"\b(Mahnung|Zahlungserinnerung)\b", re.I), _subj_word),
    DocType("Kündigung", re.compile(r"\b(Kündigungsbestätigung|Kündigung)\b", re.I), _subj_word),
    DocType("Rechnung", re.compile(
        r"\b(Jahresabrechnung|Abschlagsrechnung|Schlussrechnung|Rechnung|Gutschrift)\b", re.I), _subj_invoice),
    DocType("Vertrag", re.compile(r"\b(\w{3,}vertrag)\b", re.I), _subj_word),
]
DOC_TYPE_TITLES = [(t.name, t.title) for t in DOC_TYPES]


def detect_doc_type(page: PageInfo) -> tuple[DocType, str, float] | None:
    """Bester Dokumenttyp mit Betreff. Treffer in Überschriften zählen mehr."""
    headings = heading_lines(page)
    top_text = "\n".join(l[5] for l in page.lines if l[1] < page.height * 0.35)
    best = None
    for rank, dt in enumerate(DOC_TYPES):
        score = 0.0
        m = None
        for hl in headings:
            m = dt.title.search(hl)
            if m:
                score = 3
                break
        if not m:
            m = dt.title.search(top_text)
            score = 2 if m else 0
        if not m:
            m = dt.title.search(page.text)
            score = 1 if m else 0
        if not m:
            continue
        score -= rank * 0.01  # bei Gleichstand gewinnt der speziellere (weiter oben stehende) Typ
        if best is None or score > best[2]:
            best = (dt, dt.subject(m, page.text), score)
    return best


# --------------------------------------------------------------------------- Betreff aus dem Brieftext

RE_SUBJECT_LABEL = re.compile(r"^(?:Betreff|Betrifft|Betr\.)\s*:?\s+(?=\S)", re.I)
RE_GREETING = re.compile(r"^(Sehr\s+geehrte|Guten\s+Tag|Liebe[rs]?\s|Hallo\b)", re.I)
RE_REFERENCE = re.compile(r"^(ihre?|unsere?)?\s*(zeichen|nachricht|[\w\-]*(nummer|nr\.?|zeichen))\s*(vom\b|:|\d|$)", re.I)
RE_DATE_LINE = re.compile(r"(^|\b(den|datum:?|vom)\s+|,\s*)\d{1,2}\.\s?(\d{1,2}\.|[A-Za-zä]+)\s?\d{2,4}$", re.I)
RE_COMPANY_END = re.compile(r"\b(gmbh|mbh|ag|kg|ohg|gbr|ug|se|eg|kgaa|e\.\s?v\.?)$", re.I)


def _short(text: str) -> str:
    """Höchstens fünf Wörter, nicht mitten in 'vom', 'für' usw. abgeschnitten."""
    words = text.split()[:5]
    while len(words) > 1 and (words[-1].lower() in SMALL_WORDS or re.fullmatch(r"\d{1,2}\.", words[-1])):
        words.pop()
    return " ".join(words).strip(" ,;:-–")


def subject_line(page: PageInfo) -> str | None:
    """Betreffzeile: mit "Betreff:" beschriftet oder der kurze Absatz direkt über der Anrede."""
    for l in page.lines:
        m = RE_SUBJECT_LABEL.match(l[5])
        if m and l[1] < page.height * 0.6:
            return l[5][m.end():]
    greeting = next((l for l in page.lines if RE_GREETING.match(l[5]) and l[1] < page.height * 0.7), None)
    if greeting is None:
        return None
    above = sorted((l for l in page.lines if l[1] < greeting[1] - 4 and abs(l[0] - greeting[0]) <= 15),
                   key=lambda l: -l[1])
    if not above or greeting[1] - above[0][1] > 60:
        return None
    block = [above[0]]
    for l in above[1:]:
        if block[-1][1] - l[1] > max(l[4], 8) * 1.8:
            break
        block.append(l)
    if len(block) > 3 or any(RE_SALUTATION.match(l[5]) or RE_PLZ_LINE.match(l[5]) for l in block):
        return None  # Fließtext oder Anschrift
    for l in reversed(block):
        t = l[5]
        if len(t) > 3 and not (RE_ONLY_NUMBERS.match(t) or RE_REFERENCE.match(t) or RE_CONTACT.search(t)
                               or RE_DATE_LINE.search(t) and len(t.split()) <= 4):
            return t
    return None


def _in_letterhead(page: PageInfo, line: Line) -> bool:
    """Bei Briefen: alles über der Anschrift und die Anschrift selbst. Dort steht nie der Betreff."""
    if not page.address:
        return False
    zone = [l for l in page.lines if page.height * 0.08 < l[1] < page.height * 0.40 and l[0] < page.width * 0.55]
    start = next((l for l in zone if RE_SALUTATION.match(l[5])), None)
    if start is None:
        return False
    end = next((l for l in zone if l[1] > start[1] and abs(l[0] - start[0]) < 25 and RE_PLZ_LINE.match(l[5])), start)
    return line[1] < start[1] - 2 or (line[0] < page.width * 0.55 and line[1] <= end[1])


def free_subject(page: PageInfo, names: list[str]) -> tuple[str, str] | None:
    """(Betreff, Herkunft) für Dokumente ohne erkannten Typ. names: alle Namen des Absenders."""
    line = subject_line(page)
    found = [(line, "Betreffzeile")] if line else []
    found += [(l[5], "Überschrift") for l in heading_rows(page)
              if not _in_letterhead(page, l) and not RE_CONTACT.search(l[5])
              and not (l[1] < page.height * 0.25 and RE_COMPANY_END.search(l[5]))]
    for text, source in found:
        # auch gekürzt prüfen: "Stadtwerke Musterstadt Energie und Wasser Rechnung" darf nicht zum Namen werden
        if _short(text) and not only_sender(text, names) and not only_sender(_short(text), names):
            return _short(text), source
    return None


# --------------------------------------------------------------------------- Kassenbon

RE_PRICE = re.compile(r"(-?\d{1,5}[,.]\d{2})\s*(?:€|EUR)?\s*[A-Z*]?\s*$")
RE_RECEIPT_WORDS = re.compile(r"\b(summe|gesamt|total|zu zahlen|bar|rückgeld|kartenzahlung|ec-?karte|girocard|"
                              r"mwst|ust|netto|brutto|zwischensumme|pfand|rabatt|wechselgeld|gegeben|beleg|kasse|bon)\b", re.I)


def receipt_top_item(page: PageInfo) -> str | None:
    """Kassenbon erkennen und den teuersten Artikel liefern."""
    if page.address:
        return None  # Briefe (mit Anschriftenfeld) sind keine Kassenbons
    priced = [l for l in page.lines if RE_PRICE.search(l[5])]
    if len(priced) < 3 or not re.search(r"\b(summe|gesamt|total|zu zahlen)\b", page.text, re.I):
        return None
    if not re.search(r"\b(bar|rückgeld|kartenzahlung|ec-?karte|girocard|mwst|kasse|bon|beleg-?nr|wechselgeld)\b", page.text, re.I):
        return None
    items: list[tuple[float, str]] = []
    for l in priced:
        m = RE_PRICE.search(l[5])
        price = float(m.group(1).replace(".", "").replace(",", ".")) if "," in m.group(1) else float(m.group(1))
        label = l[5][: m.start()].strip()
        if not re.search(r"[A-Za-zÄÖÜäöü]{3}", label):
            # Preis steht in eigener Spalte: Text links auf gleicher Höhe suchen
            row = [o for o in page.lines if o is not l and abs(o[1] - l[1]) < 4 and o[2] <= l[0] + 2]
            label = " ".join(o[5] for o in sorted(row, key=lambda o: o[0])).strip()
        if not label or RE_RECEIPT_WORDS.search(label) or price <= 0:
            continue
        label = re.sub(r"^\d+\s*[xX*]\s*", "", label)          # "2 x Artikel"
        label = re.sub(r"\b\d{4,}\b", "", label)                # Artikelnummern
        label = re.sub(r"\s+", " ", label).strip(" .:-")
        if re.search(r"[A-Za-zÄÖÜäöü]{3}", label):
            items.append((price, label))
    if not items:
        return None
    _price, label = max(items)
    words = label.split()[:5]
    label = " ".join(words)
    if label.isupper():
        label = label.title()
    return label


# --------------------------------------------------------------------------- Kategorie

CATEGORY_KEYWORDS: dict[str, list[str]] = {
    "Finanzen": ["bank", "sparkasse", "volksbank", "raiffeisenbank", "commerzbank", "postbank", "comdirect", "dkb",
                 "versicherung", "allianz", "ergo", "huk", "axa", "generali", "debeka", "signal iduna", "finanzamt",
                 "rentenversicherung", "bausparkasse", "depot", "kredit", "steuer"],
    "Wohnen": ["stadtwerke", "energie", "strom", "erdgas", "wasserversorgung", "telekom", "vodafone", "telefonica",
               "rundfunk", "beitragsservice", "hausverwaltung", "vermieter", "miete", "nebenkosten", "wohnungsbau",
               "internet", "kabel"],
    "Gesundheit": ["krankenkasse", "krankenversicherung", "aok", "techniker krankenkasse", "barmer", "dak", "ikk",
                   "bkk", "arzt", "praxis", "klinik", "klinikum", "krankenhaus", "apotheke", "zahnarzt",
                   "physiotherapie", "labor"],
    "Behörden": ["stadtverwaltung", "gemeinde", "landratsamt", "bürgeramt", "bürgerbüro", "ordnungsamt", "ministerium",
                 "agentur für arbeit", "familienkasse", "jobcenter", "polizei", "amtsgericht", "standesamt",
                 "ausländerbehörde", "rathaus"],
    "Arbeit": ["arbeitgeber", "personalabteilung", "personal-nr", "gehalt", "lohn", "bezüge", "arbeitsvertrag"],
    "Fahrzeug": ["autohaus", "kfz", "werkstatt", "tüv", "dekra", "adac", "zulassungsstelle", "kraftfahrt"],
    "Einkäufe": ["kassenbon", "quittung", "garantie", "bestellung", "lieferschein"],
}


def category_by_keywords(sender: str, text: str, categories: list[str]) -> tuple[str, float] | None:
    s, t = _norm(sender), _norm(text)
    best = None
    for cat, words in CATEGORY_KEYWORDS.items():
        if cat not in categories:
            continue
        score = 0.0
        for w in words:
            rx = re.compile(rf"\b{re.escape(_norm(w))}")
            if rx.search(s):
                score += 2
            elif rx.search(t):
                score += 0.5
        if score and (best is None or score > best[1]):
            best = (cat, score)
    return best


# --------------------------------------------------------------------------- Gesamt

@dataclass
class Recognition:
    sender: str = ""
    category: str = ""
    subject: str = ""
    doc_type: str = ""
    hints: dict[str, str] = field(default_factory=dict)   # Feld -> Herkunft (für die Oberfläche)
    unsure: list[str] = field(default_factory=list)       # Felder, die geprüft werden sollten
    raw_sender: str = ""                                  # Absender, wie ihn die Erkennung gelesen hat
    ctx: dict[str, str] = field(default_factory=dict)     # Werte für Betreff-Vorlagen (jahr, zeitraum)


def letterhead_and_footer_text(page: PageInfo) -> str:
    """Briefkopf, Infoblock rechts und Fußzeile: dort stehen die Merkmale des Absenders, nicht im Brieftext."""
    w, h = page.width, page.height
    return "\n".join(l[5] for l in page.lines
                     if l[1] < h * 0.25 or l[1] > h * 0.85 or (l[0] > w * 0.55 and l[1] < h * 0.45))


def context(subject: str, text: str, doc_year: int | None) -> dict[str, str]:
    ctx: dict[str, str] = {}
    period = re.search(r"\b(19|20)\d{2}-\d{2}\b", subject or "")
    ctx_period = period.group(0) if period else _period(text)
    if ctx_period:
        ctx["zeitraum"] = ctx_period
    year = _year_in(subject or "") or (ctx_period[:4] if ctx_period else None) or (str(doc_year) if doc_year else None)
    if year:
        ctx["jahr"] = year
    return ctx


def recognize(pages: list[PageInfo], categories: list[str], known: dict[str, list[str]],
              rules=None, doc_year: int | None = None) -> Recognition:
    """known: Kategorie -> Absender (Ordner im Archiv); rules: gelernte Regeln (bob.rules.Rules)."""
    r = Recognition()
    if not pages:
        return r
    first = pages[0]
    learned_names = dict(rules.names()) if rules else {}
    known_names = sorted({s for names in known.values() for s in names} | set(learned_names), key=len, reverse=True)

    # Kassenbon?
    top_item = receipt_top_item(first)

    # Absender
    cands = sender_candidates(first, known_names)
    if rules:
        ids = _identifiers(letterhead_and_footer_text(first))
        for rule, ident in rules.by_identifier(ids):
            cands.append(Candidate(rule.name, 9, f"Merkmal {ident}"))
        # Schreibweisen auf den gelernten Absender abbilden und gleiche zusammenfassen
        merged: dict[str, Candidate] = {}
        for c in cands:
            name = learned_names.get(c.value) or rules.canonical(c.value)
            key = _norm(name)
            # Genau so gelesen, wie der Nutzer es schon einmal abgelegt hat: das zählt als sicher
            score = max(c.score, LEARNED_SCORE) if rules.find(c.value) else c.score
            if key in merged:
                merged[key].score = max(merged[key].score, score) + 1
            else:
                source = c.source
                if name != c.value or c.source == "bekannter Absender" and name in learned_names.values():
                    source = "gelernter Absender" if not c.source.startswith("Merkmal") else c.source
                merged[key] = Candidate(name, score, source)
        raw_best = cands and max(cands, key=lambda c: c.score)
        r.raw_sender = raw_best.value if raw_best else ""
        cands = sorted(merged.values(), key=lambda c: -c.score)
    elif cands:
        r.raw_sender = cands[0].value
    if cands:
        best = cands[0]
        r.sender = best.value
        r.hints["sender"] = best.source
        if best.score < 6 or (len(cands) > 1 and cands[1].score >= best.score - 1):
            r.unsure.append("sender")
    else:
        r.unsure.append("sender")

    # Dokumenttyp / Betreff
    dt = detect_doc_type(first)
    if top_item and (dt is None or dt[2] < 2.5):
        r.subject, r.doc_type = top_item, "Kassenbon"
        r.hints["subject"] = "teuerster Artikel"
    elif dt:
        r.doc_type, r.subject = dt[0].name, dt[1]
        r.hints["subject"] = f"Dokumenttyp {dt[0].name}"
        if dt[2] < 2:
            r.unsure.append("subject")
    else:
        rl = return_line(first)
        names = [r.sender, r.raw_sender, name_from_return_line(rl) if rl else "",
                 *(c.value for c in cands if c.score >= LEARNED_SCORE)]
        own = rules.find(r.sender) if rules and r.sender else None
        if own:
            names += [own.name, *own.aliases]
        free = free_subject(first, [n for n in names if n])
        if free:
            r.subject, r.hints["subject"] = free
        r.unsure.append("subject")
    r.ctx = context(r.subject, first.text, doc_year)
    learned_subject = rules.subject_for(r.sender, r.doc_type, r.ctx) if rules and r.sender else None
    if learned_subject:
        r.subject = learned_subject
        r.hints["subject"] = "gelernte Vorlage"
        if "subject" in r.unsure:
            r.unsure.remove("subject")

    # Kategorie
    rule = rules.find(r.sender) if rules and r.sender else None
    owners = [c for c, names in known.items() if r.sender in names and c in categories]
    if rule and rule.category in categories:
        r.category, r.hints["category"] = rule.category, "gelernt"
    elif len(owners) == 1:
        r.category, r.hints["category"] = owners[0], "bekannter Absender"
    elif r.doc_type == "Kassenbon" and "Einkäufe" in categories:
        r.category, r.hints["category"] = "Einkäufe", "Kassenbon"
    elif dt and dt[0].category in categories:
        r.category, r.hints["category"] = dt[0].category, f"Dokumenttyp {dt[0].name}"
    else:
        kw = category_by_keywords(r.sender, first.text, categories)
        if kw:
            r.category, r.hints["category"] = kw[0], "Stichwörter"
            if kw[1] < 2:
                r.unsure.append("category")
        else:
            r.unsure.append("category")
    return r


def _identifiers(text: str) -> set[str]:
    return extract_identifiers(text)
