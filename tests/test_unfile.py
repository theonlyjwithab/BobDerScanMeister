"""Ablegen rückgängig machen: Datei, Stapel und Gelerntes."""
import copy
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from bob import archive, archive_index, db, examples, rules, service
from bob.analysis import ocr
from bob.server import app
from tests.conftest import letter_first_page, make_letter_pdf


@pytest.fixture(autouse=True)
def fresh_rules():
    rules.reset_cache()
    yield
    rules.reset_cache()


def batch(inbox, name, *senders, date="03.02.2025"):
    path = make_letter_pdf(inbox / name, [letter_first_page(s, date) for s in senders])
    batch_id = service.register(path)
    service.analyze(batch_id)
    return batch_id


def file(batch_id, key="0", **fields):
    if fields:
        service.set_fields(batch_id, key, fields)
    return Path(service.file_doc(batch_id, key)["docs"][key]["filed"])


def snapshot():
    return copy.deepcopy(rules.load())


def test_undo_reopens_finished_batch(folders):
    inbox, arch = folders
    b = batch(inbox, "scan.pdf", "Stadtwerke")
    out = file(b, sender="Statdwerke", subject="Strom", category="Wohnen")
    assert db.get(b)["status"] == "abgelegt" and not (inbox / "scan.pdf").exists()

    client = TestClient(app)
    res = client.post(f"/api/batches/{b}/docs/0/unfile").json()
    assert res["notes"] == []
    assert res["batch"]["status"] == "bereit"
    d = res["batch"]["docs"][0]
    assert d["filed"] is None and (d["sender"], d["subject"]) == ("Statdwerke", "Strom")
    assert (inbox / "scan.pdf").exists()
    assert not out.parent.exists()                       # vertippter Absender ist nicht mehr "bekannt"
    assert not [p for p in arch.rglob("*") if p.is_file()]
    assert archive_index.count() == 0 and examples.count() == 0
    assert rules.load() == rules.Rules()
    assert client.post(f"/api/batches/{b}/docs/0/unfile").status_code == 409

    again = file(b, sender="Stadtwerke")
    assert again.name == out.name and again.parent.name == "Stadtwerke"
    assert db.get(b)["status"] == "abgelegt"
    assert client.get(f"/api/batches/{b}/pages/0.png?w=120").status_code == 200


def test_undo_one_of_two_keeps_the_other(folders):
    inbox, _ = folders
    b = batch(inbox, "scan.pdf", "Stadtwerke", "Sparkasse")
    first = file(b, subject="Strom", category="Wohnen")
    second = file(b, "1", subject="Auszug", category="Finanzen")
    after, notes = service.unfile(b, "0")
    assert notes == [] and after["status"] == "bereit"
    assert not first.exists() and second.exists() and after["docs"]["1"]["filed"]
    assert [r.name for r in rules.load().senders] == ["Sparkasse"]


def test_changed_pdf_is_set_aside_not_deleted(folders):
    inbox, _ = folders
    b = batch(inbox, "scan.pdf", "Stadtwerke")
    out = file(b, subject="Strom", category="Wohnen")
    out.write_bytes(out.read_bytes() + b"\n% Notiz")
    content = out.read_bytes()
    _b, notes = service.unfile(b, "0")
    saved = list((inbox / "Verworfen").rglob("*.pdf"))
    assert len(saved) == 1 and saved[0].read_bytes() == content and not out.exists()
    assert len(notes) == 1 and str(saved[0]) in notes[0]


def test_missing_pdf_and_missing_scan(folders):
    inbox, _ = folders
    b = batch(inbox, "scan.pdf", "Stadtwerke")
    out = file(b, subject="Strom", category="Wohnen")
    source = Path(db.get(b)["source_path"])
    data = source.read_bytes()
    source.unlink()
    with pytest.raises(service.ConflictError, match="Scan-Datei"):
        service.unfile(b, "0")
    assert out.exists() and db.get(b)["status"] == "abgelegt"
    source.write_bytes(data)
    out.unlink()
    after, notes = service.unfile(b, "0")
    assert after["status"] == "bereit" and "nicht mehr im Archiv" in notes[0]


def test_failure_leaves_everything_filed(folders, monkeypatch):
    inbox, _ = folders
    b = batch(inbox, "scan.pdf", "Stadtwerke")
    out = file(b, subject="Strom", category="Wohnen")
    before = db.get(b)

    def broken(*_a):
        raise archive.FilingError("kein Platz")
    monkeypatch.setattr(archive, "move_back", broken)
    with pytest.raises(archive.FilingError):
        service.unfile(b, "0")
    assert db.get(b) == before and out.exists() and Path(before["source_path"]).exists()

    def locked(*_a):
        raise PermissionError
    monkeypatch.setattr(service.os, "rename", locked)
    with pytest.raises(service.ConflictError, match="geöffnet"):
        service.unfile(b, "0")
    assert db.get(b) == before and out.exists()


def test_learning_of_later_documents_survives(folders):
    inbox, _ = folders
    one, two, three = (batch(inbox, f"{n}.pdf", "Stadtwerke") for n in "abc")
    file(two, sender="Stadtwerke Köln", subject="Strom", category="Wohnen")
    file(three, category="Wohnen")
    want = snapshot()
    assert want.find("Stadtwerke").name == "Stadtwerke Köln" and want.find("Stadtwerke").count == 2
    for b in (two, three):
        service.unfile(b, "0")
    assert rules.load() == rules.Rules()

    # dieselben Ablagen, aber vorher eine falsche, die danach zurückgenommen wird
    file(one, sender="Falsch GmbH", subject="Quatsch", category="Sonstiges")
    file(two, sender="Stadtwerke Köln", subject="Strom", category="Wohnen")
    file(three, sender="Stadtwerke Köln", category="Wohnen", subject="Strom")
    assert rules.load().find("Falsch GmbH")
    _b, notes = service.unfile(one, "0")
    assert notes == []
    got = rules.load()
    assert not got.find("Falsch GmbH")
    assert got.find("Stadtwerke").name == "Stadtwerke Köln" and got.find("Stadtwerke").count == 2
    # auch die späteren lassen sich danach noch sauber zurücknehmen
    assert service.unfile(two, "0")[1] == [] and service.unfile(three, "0")[1] == []
    assert rules.load() == rules.Rules()


def test_blocked_identifier_is_released(folders):
    inbox, _ = folders
    iban = (60, 800, "IBAN DE89 3704 0044 0532 0130 00")
    ids = []
    for name in ("Stadtwerke", "Sparkasse"):
        p = make_letter_pdf(inbox / f"{name}.pdf", [letter_first_page(name, "03.02.2025") + [iban]])
        ids.append(service.register(p))
        service.analyze(ids[-1])
        file(ids[-1], sender=name, subject="Brief", category="Sonstiges")
    assert rules.load().blocked_identifiers == ["DE89370400440532013000"]
    service.unfile(ids[1], "0")
    assert rules.load().blocked_identifiers == []
    assert rules.load().find("Stadtwerke").identifiers == ["DE89370400440532013000"]


def test_rules_edited_by_hand_are_kept(folders):
    inbox, _ = folders
    b = batch(inbox, "scan.pdf", "Stadtwerke")
    file(b, subject="Strom", category="Wohnen")
    r = rules.load()
    r.senders[0].category = "Finanzen"
    rules.save(r)
    _b, notes = service.unfile(b, "0")
    assert "Regeln" in notes[0]
    assert rules.load().senders[0].category == "Finanzen"


def test_undo_after_restart(folders):
    """Regeln werden neu aus der Datei gelesen und müssen trotzdem wiedererkannt werden."""
    inbox, _ = folders
    b = batch(inbox, "scan.pdf", "Stadtwerke")
    file(b, subject="Strom 2025", category="Wohnen", date="2025-02-03")
    rules.reset_cache()
    assert service.unfile(b, "0")[1] == []
    assert rules.load() == rules.Rules()


def test_suggestions_of_open_documents_are_taken_back(folders):
    inbox, _ = folders
    b = batch(inbox, "scan.pdf", "Stadtwerke", "Stadtwerke", "Stadtwerke")
    service.set_fields(b, "2", {"subject": "Von mir"})
    before = copy.deepcopy(db.get(b)["docs"])
    file(b, sender="Falsch GmbH", subject="Quatsch", category="Finanzen")
    spread = db.get(b)["docs"]
    assert spread["1"]["sender"] == "Falsch GmbH" and spread["1"]["subject"] == "Quatsch"
    after, _notes = service.unfile(b, "0")
    for key in ("1", "2"):
        for f in ("sender", "category", "subject", "date", "hints", "unsure", "edited"):
            assert after["docs"][key][f] == before[key][f], (key, f)
    assert after["docs"]["0"]["sender"] == "Falsch GmbH"  # das zurückgeholte behält deine Angaben


def test_duplicate_warning_disappears(folders):
    inbox, _ = folders
    b = batch(inbox, "scan.pdf", "Stadtwerke")
    out = file(b, subject="Strom", category="Wohnen")
    other = batch(inbox, "scan2.pdf", "Sparkasse")
    docs = db.get(other)["docs"]
    docs["0"]["duplicates"] = [{"path": str(out), "similarity": 1.0}]
    db.update(other, docs=docs)
    service.unfile(b, "0")
    assert db.get(other)["docs"]["0"]["duplicates"] == []


def test_filed_by_older_version(folders):
    inbox, _ = folders
    b = batch(inbox, "scan.pdf", "Stadtwerke")
    out = file(b, subject="Strom", category="Wohnen")
    docs = db.get(b)["docs"]
    del docs["0"]["filed_stat"]
    db.update(b, docs=docs)
    db.conn().execute("DELETE FROM learn_log")
    after, notes = service.unfile(b, "0")
    assert after["status"] == "bereit" and not out.exists() and len(notes) == 2
    assert list((inbox / "Verworfen").rglob("*.pdf"))


def test_image_scan_gets_its_text_layer_back(folders, monkeypatch):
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
    fields = {"sender": "Stadtwerke", "subject": "Strom", "category": "Wohnen", "date": "2025-02-03"}
    file(b, **fields)
    assert not (service.work_dir() / f"{b}.pdf").exists()
    service.unfile(b, "0")
    out = file(b)
    with pymupdf.open(out) as doc:
        assert "Stadtwerke Rechnung" in doc[0].get_text()
