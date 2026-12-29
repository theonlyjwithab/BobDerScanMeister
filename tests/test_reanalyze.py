"""Neu analysieren, wenn aus dem Stapel schon Dokumente abgelegt sind."""
import copy
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from bob import db, rules, service
from bob.analysis import ocr
from bob.server import app
from tests.conftest import follow_page, letter_first_page, make_letter_pdf

FIELDS = {"sender": "Stadtwerke Köln", "subject": "Strom", "category": "Wohnen"}


@pytest.fixture(autouse=True)
def fresh_rules():
    rules.reset_cache()
    yield
    rules.reset_cache()


def scan(inbox, pages, name="scan.pdf"):
    b = service.register(make_letter_pdf(inbox / name, pages))
    service.analyze(b)
    return b


def set_layout(b, changes):
    layout = db.get(b)["layout"]
    for i, values in changes.items():
        layout[i].update(values)
    return service.set_layout(b, layout)


def again(b):
    assert TestClient(app).post(f"/api/batches/{b}/reanalyze").status_code == 200
    assert db.get(b)["status"] == "neu"
    service.analyze(b)
    after = db.get(b)
    assert after["status"] == "bereit", after["error"]
    return after


def pages_of(b):
    return [d["pages"] for d in b["docs"].values()]


def test_open_documents_are_analyzed_filed_ones_stay(folders):
    inbox, _ = folders
    b = scan(inbox, [letter_first_page("Stadtwerke", "03.02.2025"), letter_first_page("Sparkasse", "15.03.2025"),
                     follow_page()])
    fresh = copy.deepcopy(db.get(b)["docs"]["1"])
    set_layout(b, {0: {"rotate": 180}, 2: {"split_before": True}})
    service.set_fields(b, "0", FIELDS)
    service.set_fields(b, "1", {"subject": "Vertippt"})
    out = Path(service.file_doc(b, "0")["docs"]["0"]["filed"])
    filed, content = copy.deepcopy(db.get(b)["docs"]["0"]), out.read_bytes()

    after = again(b)
    assert after["docs"]["0"] == filed and out.read_bytes() == content
    assert after["layout"][0]["rotate"] == 180
    assert pages_of(after) == [[0], [1, 2]]                 # Trennung der offenen Seiten neu vorgeschlagen
    assert after["docs"]["1"]["subject"] == fresh["subject"] and after["docs"]["1"]["edited"] == []

    # Rückgängig und der Abschluss des Stapels funktionieren danach weiter
    after, notes = service.unfile(b, "0")
    assert notes == [] and not out.exists() and rules.load() == rules.Rules()
    assert after["docs"]["0"]["sender"] == "Stadtwerke Köln"
    service.set_fields(b, "1", {"category": "Finanzen", "sender": "Sparkasse", "subject": "Auszug"})
    done, errors = service.file_all(b)
    assert errors == {} and done["status"] == "abgelegt"


def test_borders_of_filed_documents_are_fixed(folders):
    """Abgelegt mit eigener Trennung: die Automatik würde alle vier Seiten zusammenfassen."""
    inbox, _ = folders
    b = scan(inbox, [letter_first_page("Stadtwerke", "03.02.2025"), follow_page(), follow_page(), follow_page()])
    assert pages_of(db.get(b)) == [[0, 1, 2, 3]]
    set_layout(b, {1: {"split_before": True}, 3: {"split_before": True}})
    service.set_fields(b, "1", {**FIELDS, "date": "2025-02-03"})
    service.file_doc(b, "1")
    after = again(b)
    assert pages_of(after) == [[0], [1, 2], [3]]
    assert after["docs"]["1"]["filed"] and not after["docs"]["3"]["filed"]
    assert not after["layout"][3]["unsure"]


def test_removed_pages_do_not_disturb_filed_document(folders):
    """Seite davor entfernt, Seiten darin und dahinter entfernt: das abgelegte Dokument behält genau seine Seiten."""
    inbox, _ = folders
    b = scan(inbox, [letter_first_page("Stadtwerke", "03.02.2025")] + [follow_page()] * 4
             + [letter_first_page("Sparkasse", "15.03.2025")])
    set_layout(b, {i: {"blank": True} for i in (0, 2, 4)})
    assert pages_of(db.get(b)) == [[1, 3], [5]]
    service.set_fields(b, "1", {**FIELDS, "date": "2025-02-03"})
    service.file_doc(b, "1")
    after = again(b)
    assert pages_of(after) == [[0], [1, 3], [5]]            # nur Seite 0 wird neu bewertet
    assert after["docs"]["1"]["filed"]


def test_length_hints_leave_filed_documents_alone(folders, monkeypatch):
    inbox, _ = folders
    b = scan(inbox, [letter_first_page("Stadtwerke", "03.02.2025")] + [follow_page()] * 3)
    set_layout(b, {2: {"split_before": True}})
    service.set_fields(b, "0", FIELDS)
    service.file_doc(b, "0")
    monkeypatch.setattr(service, "_length_hints", lambda _pages, layout:
                        service.split.apply_length_hints(layout, lambda _g: (1, "immer 1 Seite")))
    after = again(b)
    assert pages_of(after) == [[0, 1], [2], [3]]


def test_ki_leaves_borders_of_filed_documents_alone(folders, monkeypatch):
    inbox, _ = folders
    b = scan(inbox, [letter_first_page("Stadtwerke", "03.02.2025")] + [follow_page()] * 3)
    set_layout(b, {2: {"split_before": True}})
    service.set_fields(b, "0", FIELDS)
    service.file_doc(b, "0")
    monkeypatch.setattr(service, "ki_active", lambda: True)
    monkeypatch.setattr(service.ai, "same_document", lambda *_a: False)
    monkeypatch.setattr(service.ai, "suggest_fields", lambda *_a, **_k: {})
    after = again(b)
    assert [i for i, l in enumerate(after["layout"]) if l.get("ki") == "wartet"] == [3]
    for _ in range(10):
        service.ki_step(b)
    after = db.get(b)
    assert after["ki_pending"] == 0 and pages_of(after)[0] == [0, 1] and after["docs"]["0"]["filed"]


def test_finished_or_discarded_batch_is_refused(folders):
    inbox, _ = folders
    client = TestClient(app)
    done = scan(inbox, [letter_first_page("Stadtwerke", "03.02.2025")])
    service.set_fields(done, "0", FIELDS)
    service.file_doc(done, "0")
    gone = scan(inbox, [letter_first_page("Sparkasse", "15.03.2025")], "b.pdf")
    service.discard(gone)
    for b, status in ((done, "abgelegt"), (gone, "verworfen")):
        assert client.post(f"/api/batches/{b}/reanalyze").status_code == 409
        assert db.get(b)["status"] == status


def test_changed_page_count_keeps_filed_documents(folders):
    inbox, _ = folders
    b = scan(inbox, [letter_first_page("Stadtwerke", "03.02.2025"), letter_first_page("Sparkasse", "15.03.2025")])
    service.set_fields(b, "0", FIELDS)
    service.file_doc(b, "0")
    make_letter_pdf(inbox / "scan.pdf", [letter_first_page("Stadtwerke", "03.02.2025")])
    service.reanalyze(b)
    service.analyze(b)
    after = db.get(b)
    assert after["status"] == "fehler" and "Seitenzahl" in after["error"]
    assert after["docs"]["0"]["filed"]


def test_own_text_layer_survives_reanalysis_and_undo(folders, monkeypatch):
    inbox, _ = folders
    with pymupdf.open(make_letter_pdf(inbox.parent / "t.pdf", [letter_first_page("Stadtwerke", "03.02.2025")])) as doc:
        doc[0].get_pixmap(dpi=100).save(inbox / "bon.png")

    def fake_ocr(page):
        page.insert_text((60, 100), "Stadtwerke Rechnung", render_mode=3)
        return True
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "apply", fake_ocr)
    b = service.register(inbox / "bon.png")
    service.analyze(b)
    assert again(b)["pages"][0]["ocr_done"]
    service.set_fields(b, "0", {**FIELDS, "date": "2025-02-03"})
    service.file_doc(b, "0")
    service.unfile(b, "0")
    out = service.file_doc(b, "0")["docs"]["0"]["filed"]
    with pymupdf.open(out) as doc:
        assert "Stadtwerke Rechnung" in doc[0].get_text()


def test_reanalyze_all_skips_filed_documents_and_finished_batches(folders):
    inbox, _ = folders
    client = TestClient(app)
    letters = [letter_first_page("Stadtwerke", "03.02.2025"), letter_first_page("Sparkasse", "15.03.2025")]
    untouched, partly = (scan(inbox, letters, f"{n}.pdf") for n in "ab")
    done, gone, broken = (scan(inbox, letters[:1], f"{n}.pdf") for n in "cde")
    for b in (partly, done):
        service.set_fields(b, "0", FIELDS)
        service.file_doc(b, "0")
    service.discard(gone)
    db.update(broken, status="fehler", error="kaputt")
    service.set_fields(untouched, "1", {"subject": "Vertippt"})
    filed, finished = copy.deepcopy(db.get(partly)["docs"]["0"]), db.get(done)

    assert client.post("/api/reanalyze").json() == {"batches": 3}
    assert [db.get(b)["status"] for b in (untouched, partly, done, gone, broken)] == \
        ["neu", "neu", "abgelegt", "verworfen", "neu"]
    while b := db.next_new():
        service.analyze(b["id"])
    assert all(db.get(b)["status"] == "bereit" for b in (untouched, partly, broken))
    assert db.get(partly)["docs"]["0"] == filed and db.get(done) == finished
    assert db.get(untouched)["docs"]["1"]["subject"] != "Vertippt"


def test_reanalyze_all_with_nothing_open(folders):
    assert TestClient(app).post("/api/reanalyze").json() == {"batches": 0}


def test_own_text_recognition_reads_open_pages_again(folders, monkeypatch):
    """Eine verbesserte Texterkennung wirkt beim neuen Analysieren; abgelegte Seiten behalten ihren Text."""
    inbox, _ = folders
    images = pymupdf.open()
    for sender in ("Stadtwerke", "Sparkasse"):
        with pymupdf.open(make_letter_pdf(inbox.parent / "t.pdf", [letter_first_page(sender, "03.02.2025")])) as doc:
            pix = doc[0].get_pixmap(dpi=100)
        page = images.new_page(width=595, height=842)
        page.insert_image(page.rect, pixmap=pix)
    images.save(inbox / "scan.pdf")
    images.close()
    read = []

    def reads(text):
        def apply(page):
            read.append(page.number)
            page.insert_text((60, 100), text, render_mode=3)
            page.insert_text((270, 820), "Seite 1 von 1", render_mode=3)
            return True
        return apply
    monkeypatch.setattr(ocr, "available", lambda: True)
    monkeypatch.setattr(ocr, "apply", reads("alter Text"))
    b = service.register(inbox / "scan.pdf")
    service.analyze(b)
    assert pages_of(db.get(b)) == [[0], [1]] and read == [0, 1]
    service.set_fields(b, "0", {**FIELDS, "date": "2025-02-03"})
    service.file_doc(b, "0")

    read.clear()
    monkeypatch.setattr(ocr, "apply", reads("neuer Text"))
    after = again(b)
    assert read == [1] and all(p["ocr_done"] for p in after["pages"])
    with pymupdf.open(after["work_path"]) as doc:
        texts = [p.get_text() for p in doc]
    assert "alter Text" in texts[0] and "neuer Text" in texts[1] and "alter Text" not in texts[1]
