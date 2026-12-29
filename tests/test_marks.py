"""Datum im Scan markieren und wiederfinden (alle Angaben erfunden)."""
import pymupdf
import pytest
from fastapi.testclient import TestClient

from bob import db, rules, service
from bob.analysis import marks
from bob.analysis.pages import analyze_document
from bob.server import app
from tests.conftest import make_letter_pdf

W, H = 595, 842


@pytest.fixture(autouse=True)
def fresh_rules():
    rules.reset_cache()
    yield
    rules.reset_cache()


def statement(day, label="angelegt am", dx=0, dy=0, extra=()):
    """Kontoauszug, bei dem die festen Regeln das falsche Datum ("Datum:") nehmen."""
    return [(x + dx, y + dy, t) for x, y, t in [
        (60, 50, "Musterbank eG"), (60, 140, "Musterbank eG, Musterweg 1, 12345 Musterstadt"),
        (60, 160, "Frau"), (60, 172, "Erika Beispiel"), (60, 196, "54321 Beispielstadt"),
        (330, 160, "Kontoauszug"), (500, 160, "Nr."), (540, 160, "1/2022"),
        (330, 174, f"{label} {day}"), (330, 200, "Datum: 01.02.2020"),
        (230, 360, "alter Kontostand vom 05.08.2021"), *extra]]


def box(x0, y0, x1, y1):
    return (x0 / W, y0 / H, x1 / W, y1 / H)


DATE_BOX = box(385, 162, 450, 178)


def add(inbox, name, lines):
    b = service.register(make_letter_pdf(inbox / name, [lines]))
    service.analyze(b)
    return b


def doc(b):
    return db.get(b)["docs"]["0"]


def learn(inbox, lines, rect):
    b = add(inbox, "lernen.pdf", lines)
    service.mark_date(b, "0", 0, rect)
    marked = doc(b)
    service.set_fields(b, "0", {"category": "Finanzen", "subject": "Auszug"})
    service.file_doc(b, "0")
    return marked


def test_marked_date_is_found_again_in_open_and_new_scans(folders):
    inbox, _ = folders
    waiting = add(inbox, "offen.pdf", statement("07.09.2022", dx=8, dy=-12))
    assert doc(waiting)["date"] == "2020-02-01"
    marked = learn(inbox, statement("05.08.2022"), DATE_BOX)
    assert (marked["date"], marked["date_source"]) == ("2022-08-05", "markiert")
    assert marked["date_mark"]["label"] == "angelegt am"
    assert (doc(waiting)["date"], doc(waiting)["date_source"]) == ("2022-09-07", "regel")
    # verrutscht und mit Lesefehler in der Beschriftung
    new = add(inbox, "neu.pdf", statement("06.10.2022", label="ange1egt arn", dx=-15, dy=40))
    assert (doc(new)["date"], doc(new)["hints"]["date"]) == ("2022-10-06", "steht nach „angelegt am“")


def test_rule_is_learned_only_when_filing_and_dropped_after_manual_change(folders):
    inbox, _ = folders
    b = add(inbox, "1.pdf", statement("05.08.2022"))
    service.mark_date(b, "0", 0, DATE_BOX)
    assert rules.load().senders == []
    service.set_fields(b, "0", {"date": "2022-08-09", "category": "Finanzen", "subject": "Auszug"})
    service.file_doc(b, "0")
    assert rules.load().find("Musterbank eG").dates == {}


def test_own_date_and_other_senders_stay(folders):
    inbox, _ = folders
    mine = add(inbox, "mein.pdf", statement("07.09.2022"))
    service.set_fields(mine, "0", {"date": "2022-09"})
    other = add(inbox, "andere.pdf", [(x, y, t.replace("Musterbank", "Beispielkasse")) for x, y, t in statement("07.09.2022")])
    learn(inbox, statement("05.08.2022"), DATE_BOX)
    assert doc(mine)["date"] == "2022-09"
    assert doc(other)["date"] == "2020-02-01"


def test_missing_label_leaves_the_fixed_rules_in_charge(folders):
    inbox, _ = folders
    learn(inbox, statement("05.08.2022"), DATE_BOX)
    b = add(inbox, "2.pdf", statement("07.09.2022", label="Kunde seit"))
    assert (doc(b)["date"], doc(b)["date_source"]) == ("2020-02-01", "dokument")


def test_label_above_and_no_label(tmp_path):
    def first(lines):
        with pymupdf.open(make_letter_pdf(tmp_path / "x.pdf", [lines])) as pdf:
            return analyze_document(pdf, 0.003, 0.05)[0]

    page = first([(400, 100, "Ausgabetag"), (400, 114, "05.08.2022"), (60, 300, "03.03.2022")])
    value, rule = marks.make_rule(page, 0, "2022-08-05", (398, 104, 460, 117))
    assert (value, rule["label"], rule["where"]) == ("2022-08-05", "Ausgabetag", "oben")
    moved = first([(380, 140, "Ausgabetag"), (380, 154, "06.09.2022"), (60, 300, "03.03.2022")])
    assert marks.find([moved], rule).iso == "2022-09-06"

    _, place = marks.make_rule(page, 0, "2022-03-03", (58, 290, 120, 303))
    assert place["label"] == ""
    assert marks.find([first([(70, 310, "04.04.2022")])], place).iso == "2022-04-04"
    assert marks.find([first([(70, 500, "04.04.2022")])], place) is None


@pytest.mark.parametrize("pdf_rotation", [0, 90, 180, 270])
def test_box_fits_the_shown_image_of_rotated_pages(folders, pdf_rotation):
    """Der Rahmen kommt im Seitenbild an, das eine im PDF hinterlegte Drehung schon enthält."""
    inbox, _ = folders
    path = make_letter_pdf(inbox / "gedreht.pdf", [statement("05.08.2022")])
    with pymupdf.open(path) as pdf:
        pdf[0].set_rotation(pdf_rotation)
        r = pymupdf.Rect(385, 162, 450, 178) * pdf[0].rotation_matrix
        r.normalize()
        w, h = pdf[0].rect.width, pdf[0].rect.height
        pdf.saveIncr()
    b = service.register(path)
    service.analyze(b)
    service.mark_date(b, "0", 0, (r.x0 / w, r.y0 / h, r.x1 / w, r.y1 / h))
    assert doc(b)["date"] == "2022-08-05"
    assert doc(b)["date_mark"]["label"] == "angelegt am"


def test_upside_down_scan_uses_the_same_rule(folders):
    inbox, _ = folders
    learn(inbox, statement("05.08.2022"), DATE_BOX)
    out = pymupdf.open()
    page = out.new_page(width=W, height=H)
    for x, y, t in statement("07.09.2022"):
        page.insert_text((W - x, H - y), t, fontsize=10, fontname="helv", rotate=180)
    out.save(inbox / "kopf.pdf")
    with pymupdf.open(inbox / "kopf.pdf") as pdf:
        info = analyze_document(pdf, 0.003, 0.05)[0]
    assert info.rotation == 180
    found = marks.find([info], rules.load().find("Musterbank eG").dates["Kontoauszug"])
    assert found.iso == "2022-09-07" and abs(found.y - 0.2) < 0.02


def test_api_errors_and_rule_editor(folders):
    inbox, _ = folders
    b = add(inbox, "1.pdf", statement("05.08.2022"))
    client = TestClient(app)
    url = f"/api/batches/{b}/docs/0/mark-date"
    assert "kein Text" in client.post(url, json={"page": 0, "box": box(60, 500, 200, 600)}).json()["detail"]
    assert "kein Datum" in client.post(url, json={"page": 0, "box": box(50, 150, 200, 200)}).json()["detail"]
    several = client.post(url, json={"page": 0, "box": box(320, 150, 560, 210)})
    assert several.status_code == 422 and "mehrere" in several.json()["detail"]
    assert client.post(url, json={"page": 5, "box": DATE_BOX}).status_code == 409
    assert client.post(url, json={"page": 0, "box": DATE_BOX}).json()["docs"][0]["date"] == "2022-08-05"
    service.set_fields(b, "0", {"category": "Finanzen"})
    service.file_doc(b, "0")
    again = rules.parse(rules.dump(rules.load()))
    assert again == rules.load() and again.senders[0].dates["Kontoauszug"]["label"] == "angelegt am"
    rule = client.get("/api/rules").json()["senders"][0]
    rule["dates"] = {}
    assert client.put(f"/api/rules/senders/{rule['name']}", json=rule).json()["senders"][0]["dates"] == {}
