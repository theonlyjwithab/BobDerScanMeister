from datetime import date

import pymupdf
import pytest

from bob import config, service
from bob.analysis import fields, split
from bob.analysis.pages import PageInfo, analyze_document, suggest_rotation
from tests.conftest import SAMPLE, follow_page, letter_first_page, make_letter_pdf


def analyze(path):
    s = config.Settings()
    with pymupdf.open(path) as doc:
        return analyze_document(doc, s.blank_ink_ratio, s.blank_margin)


def test_split_by_page_numbers_and_address(tmp_path):
    pdf = make_letter_pdf(tmp_path / "stapel.pdf", [
        letter_first_page("Stadtwerke Musterstadt", "03.02.2025", "Seite 1 von 2"),
        follow_page("Seite 2 von 2", closing=True),
        [],  # Leerseite
        letter_first_page("Sparkasse Beispiel", "15.03.2025"),
        follow_page(),
    ])
    pages = analyze(pdf)
    assert [p.blank for p in pages] == [False, False, True, False, False]
    assert pages[0].address and pages[3].address
    assert pages[0].pagenum == (1, 2)
    layout = split.propose(pages)
    assert split.groups(layout) == [[0, 1], [3, 4]]


def test_document_date_prefers_letter_date(tmp_path):
    pdf = make_letter_pdf(tmp_path / "brief.pdf", [[
        (60, 160, "Frau"), (60, 172, "Erika Muster"), (60, 196, "12345 Ort"),
        (60, 230, "geb. 20.09.1980"),
        (60, 250, "Vertragslaufzeit 01.01.2024 bis 31.12.2024"),
        (400, 200, "Berlin, den 14.12.2026"),
    ]])
    d, score = fields.document_date(analyze(pdf), today=date(2026, 12, 15))
    assert d == date(2026, 12, 14)
    assert score >= 4


def test_future_dates_are_ignored(tmp_path):
    pdf = make_letter_pdf(tmp_path / "brief.pdf", [[(400, 200, "Datum: 01.01.2030")]])
    d, _ = fields.document_date(analyze(pdf), today=date(2026, 12, 15))
    assert d is None


@pytest.mark.parametrize("lines, expected", [
    ([(400, 200, "02/2023")], date(2023, 2, 1)),
    ([(60, 250, "Abrechnung 02/2023")], date(2023, 2, 1)),
    ([(60, 600, "Beitrag für 2 / 2023")], date(2023, 2, 1)),
    # Ein beiläufiges Datum im Text schlägt den beschrifteten Monat nicht, ein echtes Briefdatum schon
    ([(400, 200, "Datum: 02/2023"), (60, 330, "Ihr Schreiben 12.01.2023 haben wir erhalten")], date(2023, 2, 1)),
    ([(400, 200, "Berlin, den 14.03.2023"), (60, 250, "Abrechnung 02/2023")], date(2023, 3, 14)),
    ([(60, 200, "14.03.2023"), (60, 250, "Abrechnung 02/2023")], date(2023, 3, 14)),
    ([(60, 230, "geb. 20.09.1980"), (60, 300, "Abrechnung 02/2023")], date(2023, 2, 1)),
])
def test_month_and_year_only(tmp_path, lines, expected):
    pdf = make_letter_pdf(tmp_path / "brief.pdf", [lines])
    d, score = fields.document_date(analyze(pdf), today=date(2026, 12, 15))
    assert d == expected
    assert score >= fields.MIN_SCORE


@pytest.mark.parametrize("line", [
    (60, 250, "Rechnung Nr. 02/2023"),
    (60, 250, "Rechnungsnummer: 02/2023"),
    (60, 250, "Aktenzeichen 4711/02/2023"),
    (60, 250, "Vordruck 123 Stand 02/2023"),
    (60, 250, "Zeitraum 01/2023 - 03/2023"),
    (60, 250, "gültig bis 02/2023"),
    (60, 250, "Termin 02/2030"),
    (60, 250, "Kennzahl 13/2023"),
    (60, 820, "KV 17 02/2023"),
])
def test_not_a_document_month(tmp_path, line):
    pdf = make_letter_pdf(tmp_path / "brief.pdf", [[line]])
    d, score = fields.document_date(analyze(pdf), today=date(2026, 12, 15))
    assert d is None or score < fields.MIN_SCORE


def test_statement_number_is_not_a_month(tmp_path):
    """"Nr." steht mit Abstand vor "1/2022", das Datum hat ein Leerzeichen zu viel."""
    old = (230, 360, "alter Kontostand vom 05.08.2021")
    number = [(330, 160, "Kontoauszug"), (500, 160, "Nr."), (540, 160, "1/2022")]
    pdf = make_letter_pdf(tmp_path / "a.pdf", [[*number, (330, 174, "erstellt am 05.08 .2022 21:17"), old]])
    assert fields.document_date(analyze(pdf))[0] == date(2022, 8, 5)
    for lines in (number, [(330, 160, "Kontoauszug 1/2022")]):
        pdf = make_letter_pdf(tmp_path / "b.pdf", [[*lines, old]])
        assert fields.document_date(analyze(pdf))[1] < fields.MIN_SCORE


@pytest.mark.parametrize("line, value, source", [
    ("Abrechnung 02/2023", "2023-02", "monat"),
    ("Datum: 03.2026", "2026-03", "monat"),
    ("Abrechnung März 2026", "2026-03", "monat"),
    ("Jahresabrechnung 2025", "2025", "jahr"),
    ("2025", "2025", "jahr"),
    ("Datum: 14. 03.2026", "2026-03-14", "dokument"),
    ("14. März 2026", "2026-03-14", "dokument"),
    # keine Jahreszahl des Dokuments: Scan-Datum
    ("Postfach 2010", "2026-12-15", "scan"),
    ("Telefon 0261 2012", "2026-12-15", "scan"),
    ("Kundennummer 2015", "2026-12-15", "scan"),
    ("Kunde seit 2015", "2026-12-15", "scan"),
    ("Wir haben die Bedingungen zuletzt geändert im Jahr 2019", "2026-12-15", "scan"),
])
def test_date_is_only_as_precise_as_the_document(tmp_path, line, value, source):
    pdf = make_letter_pdf(tmp_path / "brief.pdf", [[(60, 250, line)]])
    f = service.auto_fields(analyze(pdf), "2026-12-15")
    assert (f["date"], f["date_source"]) == (value, source)


@pytest.mark.parametrize("lines, value, source", [
    # nur im Fließtext
    ([(60, 250, "Ihr Anruf am 14.03.2026 bei uns")], "2026-03-14", "unsicher"),
    # zwei gleich deutliche Angaben
    ([(400, 150, "14.03.2026"), (400, 170, "17.03.2026")], "2026-03-14", "unsicher"),
    ([(60, 250, "Abrechnung 02/2023"), (60, 270, "Abrechnung 03/2023")], "2023-02", "unsicher"),
    # dasselbe Datum zweimal, passender Monat oder deutlich schwächere Angabe daneben
    ([(400, 150, "14.03.2026"), (400, 170, "14.03.2026")], "2026-03-14", "dokument"),
    ([(400, 150, "14.03.2026"), (400, 170, "Abrechnung 03/2026")], "2026-03-14", "dokument"),
    ([(400, 150, "Datum: 14.03.2026"), (60, 300, "Ihr Anruf am 10.03.2026 bei uns")], "2026-03-14", "dokument"),
])
def test_ambiguous_date_is_marked(tmp_path, lines, value, source):
    pdf = make_letter_pdf(tmp_path / "brief.pdf", [lines])
    f = service.auto_fields(analyze(pdf), "2026-12-15")
    assert (f["date"], f["date_source"]) == (value, source)


def test_rotation_from_text_direction():
    assert suggest_rotation({(1, 0): 500, (0, -1): 8}) == 0
    assert suggest_rotation({(-1, 0): 400}) == 180
    assert suggest_rotation({(0, -1): 400}) == 90
    assert suggest_rotation({(0, 1): 400}) == 270
    assert suggest_rotation({(1, 0): 5}) == 0  # zu wenig Text


def test_upside_down_page_is_detected(tmp_path):
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    for i in range(10):
        page.insert_text((500, 700 - i * 20), "Dieser Text steht auf dem Kopf", fontsize=11, rotate=180)
    path = tmp_path / "kopf.pdf"
    doc.save(path)
    assert analyze(path)[0].rotation == 180


def test_pageinfo_roundtrip():
    p = PageInfo(index=0, width=595, height=842, lines=[(1, 2, 3, 4, 10, "x")], pagenum=(1, 2))
    assert PageInfo.from_dict(p.to_dict()) == p


@pytest.mark.skipif(not SAMPLE.exists(), reason="echter Beispiel-Scan fehlt")
def test_real_sample_batch():
    """Echter Stapel: 12 Dokumente, 11 leere Rückseiten (mit Lochung und Randnummer)."""
    pages = analyze(SAMPLE)
    blanks = [p.index + 1 for p in pages if p.blank]
    assert blanks == [2, 4, 6, 8, 10, 12, 14, 16, 18, 22, 26]
    groups = split.groups(split.propose(pages))
    assert [[i + 1 for i in g] for g in groups] == [
        [1], [3], [5], [7], [9], [11], [13], [15], [17], [19, 20], [21], [23, 24, 25]]
    dates = [fields.document_date([pages[i] for i in g])[0] for g in groups]
    assert all(dates)
    assert dates[0] == date(2021, 11, 29)    # "Koblenz, den 29.11.2021"
    assert dates[7] == date(2024, 4, 23)     # "übermittelt am 23.04.2024"
    assert dates[9] == date(2020, 4, 20)     # Infoblock oben rechts
