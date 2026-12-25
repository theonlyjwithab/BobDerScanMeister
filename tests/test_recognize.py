import pymupdf
import pytest

from bob import config, db, service
from bob.analysis import ai, recognize, split
from bob.analysis.pages import analyze_document
from tests.conftest import SAMPLE, follow_page, letter_first_page, make_letter_pdf

CATS = config.DEFAULT_CATEGORIES


def analyze(path):
    s = config.Settings()
    with pymupdf.open(path) as doc:
        return analyze_document(doc, s.blank_ink_ratio, s.blank_margin)


def test_tidy_name():
    assert recognize.tidy_name("Landesamt für Finanzen (LfF)") == "Landesamt für Finanzen"
    assert recognize.tidy_name("LANDESAMT FÜR FINANZEN") == "Landesamt für Finanzen"
    assert recognize.tidy_name("KIT") == "KIT"
    assert recognize.tidy_name("Stadtwerke Musterstadt GmbH") == "Stadtwerke Musterstadt GmbH"


def test_name_from_return_line():
    f = recognize.name_from_return_line
    assert f("Landesamt für Finanzen (LfF) / 56073 Koblenz / Hoevelstr. 10") == "Landesamt für Finanzen (LfF)"
    assert f("KIT Postfach 6980, 76049 Karlsruhe") == "KIT"
    assert f("LfF Hoevelstr. 10 56073 Koblenz") == "LfF"
    assert f("Stadtwerke · Musterweg 1 · 12345 Musterstadt") == "Stadtwerke"


def test_letterhead_with_abbreviation_beats_short_return_line(tmp_path):
    pdf = make_letter_pdf(tmp_path / "b.pdf", [[
        (60, 50, "Karlsruher Institut für"),
        (60, 62, "Technologie (KIT)"),
        (60, 74, "Kaiserstraße 12"),
        (60, 140, "KIT Postfach 6980, 76049 Karlsruhe"),
        (60, 160, "Frau"), (60, 172, "Erika Muster"), (60, 196, "12345 Ort"),
        (60, 280, "Meldebescheinigung zur Sozialversicherung"),
        (60, 300, "Abmeldung (Beschäftigungsende)"),
    ]])
    r = recognize.recognize(analyze(pdf), CATS, {})
    assert r.sender == "Karlsruher Institut für Technologie"
    assert r.subject == "SV-Meldung Abmeldung"
    assert r.category == "Arbeit"


def test_known_sender_from_archive_sets_category(tmp_path):
    pdf = make_letter_pdf(tmp_path / "b.pdf", [letter_first_page("Stadtwerke Musterstadt", "03.02.2025")])
    known = {"Wohnen": ["Stadtwerke Musterstadt"], "Finanzen": ["Sparkasse"]}
    r = recognize.recognize(analyze(pdf), CATS, known)
    assert r.sender == "Stadtwerke Musterstadt"
    assert r.hints["sender"] == "bekannter Absender"
    assert r.category == "Wohnen"
    assert r.hints["category"] == "bekannter Absender"


def test_receipt_most_expensive_item(tmp_path):
    pdf = make_letter_pdf(tmp_path / "bon.pdf", [[
        (200, 40, "ELEKTROMARKT MUSTER"),
        (200, 55, "Hauptstr. 1, 12345 Musterstadt"),
        (100, 120, "USB-Kabel"), (400, 120, "9,99 A"),
        (100, 135, "WASCHMASCHINE WM 500"), (400, 135, "499,00 A"),
        (100, 150, "Batterien AA"), (400, 150, "4,49 A"),
        (100, 180, "SUMME"), (400, 180, "513,48"),
        (100, 195, "Kartenzahlung girocard"), (400, 195, "513,48"),
        (100, 220, "MwSt 19% 81,98"),
    ]])
    r = recognize.recognize(analyze(pdf), CATS, {})
    assert r.doc_type == "Kassenbon"
    assert r.subject == "Waschmaschine Wm 500"
    assert r.category == "Einkäufe"
    assert r.sender == "Elektromarkt Muster"


@pytest.mark.skipif(not SAMPLE.exists(), reason="echter Beispiel-Scan fehlt")
def test_real_sample_recognition():
    pages = analyze(SAMPLE)
    groups = split.groups(split.propose(pages))
    got = [recognize.recognize([pages[i] for i in g], CATS, {}) for g in groups]
    assert [r.sender for r in got] == ["Landesamt für Finanzen"] * 4 + ["Karlsruher Institut für Technologie"] * 4 \
        + ["Landesamt für Finanzen"] * 4
    assert [r.subject for r in got] == [
        "Lohnsteuerbescheinigung 2021", "Lohnsteuerbescheinigung 2021", "Lohnsteuerbescheinigung 2021",
        "Lohnsteuerbescheinigung 2022", "Lohnsteuerbescheinigung 2023", "Lohnsteuerbescheinigung 2024",
        "Lohnsteuerbescheinigung 2024", "SV-Meldung Abmeldung", "SV-Meldung Anmeldung",
        "Bezügemitteilung 2020-04", "SV-Meldung Anmeldung", "Bezügemitteilung 2020-07"]
    assert {r.category for r in got} == {"Arbeit"}
    assert all(not r.unsure for r in got)


# --------------------------------------------------------------------------- KI-Schritt (mit Attrappe)

@pytest.fixture
def fake_ki(monkeypatch):
    calls = {"fields": 0, "boundary": 0, "examples": []}

    def suggest_fields(_llm, text, categories, known, rules, examples=None):
        calls["fields"] += 1
        calls["examples"].append(examples or [])
        return {"sender": "KI-Absender", "category": "Finanzen", "subject": "KI Betreff"}

    def same_document(_llm, prev, nxt):
        calls["boundary"] += 1
        return False

    monkeypatch.setattr(service, "ki_active", lambda: True)
    monkeypatch.setattr(ai, "suggest_fields", suggest_fields)
    monkeypatch.setattr(ai, "same_document", same_document)
    return calls


def test_ki_fills_only_unsure_fields_and_respects_user(folders, fake_ki):
    inbox, _ = folders
    # Brief ohne Rücksendezeile, Briefkopf und Dokumenttyp: Regeln bleiben unsicher
    scan = make_letter_pdf(inbox / "s.pdf", [[(60, 300, "Hallo, anbei die Unterlagen wie besprochen."),
                                              (400, 200, "Berlin, den 01.02.2025")]])
    batch_id = service.register(scan)
    service.analyze(batch_id)
    b = db.get(batch_id)
    d = b["docs"]["0"]
    assert d["ki"] == "wartet" and set(d["unsure"]) == {"sender", "category", "subject"}
    assert b["ki_pending"] == 1

    service.set_fields(batch_id, "0", {"subject": "Mein Betreff"})   # Nutzer war schneller
    service.ki_step(batch_id)
    d = db.get(batch_id)["docs"]["0"]
    assert d["subject"] == "Mein Betreff"
    assert d["sender"] == "KI-Absender" and d["hints"]["sender"] == "KI"
    assert d["category"] == "Finanzen"
    assert d["ki"] == "fertig"
    assert db.get(batch_id)["ki_pending"] == 0
    assert fake_ki["fields"] == 1


def test_ki_leaves_sure_fields_alone(folders, fake_ki):
    inbox, _ = folders
    scan = make_letter_pdf(inbox / "s.pdf", [letter_first_page("Stadtwerke", "03.02.2025")])
    batch_id = service.register(scan)
    service.analyze(batch_id)
    d = db.get(batch_id)["docs"]["0"]
    assert d["sender"] == "Stadtwerke" and "sender" not in d["unsure"]
    service.ki_step(batch_id)
    d = db.get(batch_id)["docs"]["0"]
    assert d["sender"] == "Stadtwerke"


def test_ki_decides_unsure_boundary(folders, fake_ki):
    inbox, _ = folders
    # Zwei Seiten ohne klare Hinweise: Regel sagt "Fortsetzung" (unsicher), KI sagt "neues Dokument"
    scan = make_letter_pdf(inbox / "s.pdf", [follow_page(), follow_page()])
    batch_id = service.register(scan)
    service.analyze(batch_id)
    b = db.get(batch_id)
    assert b["layout"][1]["ki"] == "wartet"
    assert split.groups(b["layout"]) == [[0, 1]]
    service.ki_step(batch_id)
    b = db.get(batch_id)
    assert b["layout"][1]["ki"] == "ja"
    assert split.groups(b["layout"]) == [[0], [1]]
    assert any("KI" in r for r in b["layout"][1]["reasons"])
    assert fake_ki["boundary"] == 1


def test_ki_does_not_touch_boundary_user_decided(folders, fake_ki):
    inbox, _ = folders
    scan = make_letter_pdf(inbox / "s.pdf", [follow_page(), follow_page()])
    batch_id = service.register(scan)
    service.analyze(batch_id)
    layout = [{k: l[k] for k in ("blank", "rotate", "split_before")} for l in db.get(batch_id)["layout"]]
    # Nutzer trennt und führt wieder zusammen: die Stelle gilt danach als von ihm entschieden
    service.set_layout(batch_id, [layout[0], {**layout[1], "split_before": True}])
    service.set_layout(batch_id, layout)
    service.ki_step(batch_id)
    assert fake_ki["boundary"] == 0
    assert split.groups(db.get(batch_id)["layout"]) == [[0, 1]]


def test_ki_gets_similar_filed_documents_as_examples(folders, fake_ki):
    inbox, _ = folders
    body = [(60, 300, "Hallo, anbei die Unterlagen zum Gartenverein wie besprochen."),
            (60, 320, "Der Mitgliedsbeitrag für die Parzelle wird im März fällig."),
            (400, 200, "Berlin, den 01.02.2025")]
    first = service.register(make_letter_pdf(inbox / "a.pdf", [body]))
    service.analyze(first)
    service.set_fields(first, "0", {"sender": "Gartenverein Grünland", "category": "Wohnen",
                                    "subject": "Mitgliedsbeitrag Parzelle"})
    service.file_doc(first, "0")

    second = service.register(make_letter_pdf(inbox / "b.pdf", [body]))
    service.analyze(second)
    service.ki_step(second)
    shots = fake_ki["examples"][-1]
    assert shots and shots[0]["sender"] == "Gartenverein Grünland"
    assert shots[0]["subject"] == "Mitgliedsbeitrag Parzelle"
    assert "Gartenverein" in shots[0]["excerpt"]
