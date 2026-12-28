import shutil
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from bob import archive, db, service
from bob.server import app
from tests.conftest import SAMPLE, follow_page, letter_first_page, make_letter_pdf


def test_filename_and_cleaning():
    assert archive.filename("2026-12-14", "Projekt") == "261214 Projekt.pdf"
    assert archive.filename("2026-03", "Projekt") == "2603 Projekt.pdf"
    assert archive.filename("2026", "Projekt") == "26 Projekt.pdf"
    assert archive.filename("2026-01-05", ' Rechnung: "März"/April? ') == "260105 Rechnung März April.pdf"
    assert archive.clean_part("Müller & Söhne GmbH.") == "Müller & Söhne GmbH"
    assert archive.clean_part("CON") == "_CON"


def test_validate():
    ok = {"date": "2026-12-14", "subject": "Projekt", "category": "Arbeit", "sender": "KIT"}
    assert archive.validate(ok) == {}
    assert set(archive.validate({**ok, "date": "", "sender": " "})) == {"date", "sender"}
    for d in ("2026-03", "2026"):
        assert archive.validate({**ok, "date": d}) == {}
    for d in ("2026-13", "2026-02-30", "26", "03.2026"):
        assert set(archive.validate({**ok, "date": d})) == {"date"}


@pytest.mark.parametrize("value, name, created", [("2026-03", "2603 Brief.pdf", "D:202603"), ("2026", "26 Brief.pdf", "D:2026")])
def test_files_with_incomplete_date(tmp_path, folders, value, name, created):
    _inbox, arch = folders
    src = make_letter_pdf(tmp_path / "s.pdf", [letter_first_page("A", "01.02.2025")])
    out = archive.file_document(src, [0], {}, {"date": value, "subject": "Brief", "category": "Sonstiges", "sender": "A"}, arch)
    assert out.name == name
    with pymupdf.open(out) as doc:
        assert doc.metadata["creationDate"] == created


def test_never_overwrites(tmp_path, folders):
    _inbox, arch = folders
    src = make_letter_pdf(tmp_path / "s.pdf", [letter_first_page("A", "01.02.2025")])
    f = {"date": "2025-02-01", "subject": "Brief", "category": "Sonstiges", "sender": "A"}
    p1 = archive.file_document(src, [0], {}, f, arch)
    p2 = archive.file_document(src, [0], {}, f, arch)
    assert p1.name == "250201 Brief.pdf"
    assert p2.name == "250201 Brief (2).pdf"
    assert not list(p1.parent.glob("*.bobtmp"))


def test_filed_pdf_keeps_text_rotation_and_metadata(tmp_path, folders):
    _inbox, arch = folders
    src = make_letter_pdf(tmp_path / "s.pdf", [letter_first_page("A", "01.02.2025"), follow_page()])
    f = {"date": "2025-02-01", "subject": "Brief", "category": "Sonstiges", "sender": "A"}
    out = archive.file_document(src, [0, 1], {1: 90}, f, arch)
    with pymupdf.open(out) as doc:
        assert doc.page_count == 2
        assert "Musterweg" in doc[0].get_text()
        assert doc[1].rotation == 90
        assert doc.metadata["title"] == "Brief"
        assert doc.metadata["author"] == "A"


def test_full_flow_via_api(tmp_path, folders):
    inbox, arch = folders
    scan = make_letter_pdf(inbox / "scan.pdf", [
        letter_first_page("Stadtwerke", "03.02.2025", "Seite 1 von 2"),
        follow_page("Seite 2 von 2"),
        [],
        letter_first_page("Sparkasse", "15.03.2025"),
    ])
    batch_id = service.register(scan)
    service.analyze(batch_id)
    client = TestClient(app)  # ohne Kontextmanager: Hintergrund-Thread startet nicht

    b = client.get(f"/api/batches/{batch_id}").json()
    assert b["status"] == "bereit"
    assert [d["pages"] for d in b["docs"]] == [[0, 1], [3]]
    assert [d["date"] for d in b["docs"]] == ["2025-02-03", "2025-03-15"]

    # Trennung korrigieren und wieder zurücknehmen
    layout = [{k: l[k] for k in ("blank", "rotate", "split_before")} for l in b["layout"]]
    layout[1]["split_before"] = True
    b = client.put(f"/api/batches/{batch_id}/layout", json={"layout": layout}).json()
    assert [d["pages"] for d in b["docs"]] == [[0], [1], [3]]
    layout[1]["split_before"] = False
    b = client.put(f"/api/batches/{batch_id}/layout", json={"layout": layout}).json()
    assert [d["pages"] for d in b["docs"]] == [[0, 1], [3]]

    # Regeln haben vorausgefüllt: Absender aus der Rücksendezeile, Betreff aus dem Dokumenttyp
    d0 = b["docs"][0]
    assert d0["sender"] == "Stadtwerke"
    assert d0["hints"]["sender"] == "Rücksendezeile"
    assert d0["subject"] == "Rechnung"

    # Unvollständige Felder: Ablage wird abgelehnt
    client.put(f"/api/batches/{batch_id}/docs/0", json={"subject": ""})
    r = client.post(f"/api/batches/{batch_id}/docs/0/file")
    assert r.status_code == 422

    client.put(f"/api/batches/{batch_id}/docs/0", json={"subject": "Stromabrechnung 2025", "category": "Wohnen", "sender": "Stadtwerke"})
    b = client.post(f"/api/batches/{batch_id}/docs/0/file").json()
    assert b["docs"][0]["filed"].endswith(str(Path("Wohnen", "Stadtwerke", "250203 Stromabrechnung 2025.pdf")))
    assert scan.exists()  # Original bleibt, bis alles abgelegt ist

    # Abgelegtes Dokument darf nicht mehr verändert werden
    layout[1]["split_before"] = True
    assert client.put(f"/api/batches/{batch_id}/layout", json={"layout": layout}).status_code == 409

    client.put(f"/api/batches/{batch_id}/docs/3", json={"subject": "Kontoauszug", "category": "Finanzen", "sender": "Sparkasse"})
    res = client.post(f"/api/batches/{batch_id}/file-all").json()
    assert res["errors"] == {}
    assert res["batch"]["status"] == "abgelegt"
    assert (arch / "Finanzen" / "Sparkasse" / "250315 Kontoauszug.pdf").exists()
    assert not scan.exists()
    assert list((inbox / "Verarbeitet").rglob("scan.pdf"))

    # Seitenbild bleibt nach dem Verschieben des Originals abrufbar
    assert client.get(f"/api/batches/{batch_id}/pages/0.png?w=120").status_code == 200


def test_discard_moves_original(folders):
    inbox, _arch = folders
    scan = make_letter_pdf(inbox / "falsch.pdf", [letter_first_page("A", "01.02.2025")])
    batch_id = service.register(scan)
    service.analyze(batch_id)
    service.discard(batch_id)
    assert db.get(batch_id)["status"] == "verworfen"
    assert list((inbox / "Verworfen").rglob("falsch.pdf"))


def test_discarded_batch_is_listed_and_can_be_restored(folders):
    inbox, _arch = folders
    scan = make_letter_pdf(inbox / "doch.pdf", [letter_first_page("A", "01.02.2025"), letter_first_page("B", "03.04.2025")])
    batch_id = service.register(scan)
    service.analyze(batch_id)
    client = TestClient(app)
    layout = [{k: l[k] for k in ("blank", "rotate", "split_before")} for l in db.get(batch_id)["layout"]]
    layout[1]["split_before"] = False  # Korrektur des Nutzers
    client.put(f"/api/batches/{batch_id}/layout", json={"layout": layout})
    client.put(f"/api/batches/{batch_id}/docs/0", json={"subject": "Mein Betreff"})
    client.post(f"/api/batches/{batch_id}/discard")
    assert not scan.exists()

    listed = client.get("/api/batches?status=verworfen").json()
    assert [b["id"] for b in listed] == [batch_id]
    assert batch_id not in [b["id"] for b in client.get("/api/batches").json()]

    # Inzwischen liegt eine gleichnamige neue Datei im Eingang: nichts wird überschrieben
    scan.write_bytes(b"neu")
    b = client.post(f"/api/batches/{batch_id}/restore").json()
    assert b["status"] == "bereit"
    assert Path(b["source_path"]) == inbox / "doch (2).pdf"
    assert scan.read_bytes() == b"neu"
    assert [d["pages"] for d in b["docs"]] == [[0, 1]]          # Korrekturen bleiben erhalten
    assert b["docs"][0]["subject"] == "Mein Betreff"
    assert not client.get("/api/batches?status=verworfen").json()
    assert client.post(f"/api/batches/{batch_id}/restore").status_code == 409


def test_restore_reanalyzes_when_ocr_copy_is_gone(folders):
    inbox, _arch = folders
    scan = make_letter_pdf(inbox / "alt.pdf", [letter_first_page("A", "01.02.2025")])
    batch_id = service.register(scan)
    service.analyze(batch_id)
    service.discard(batch_id)
    b = db.get(batch_id)
    pages = [{**p, "ocr_done": True} for p in b["pages"]]  # wie ein früher verworfener Scan ohne Arbeitskopie
    db.update(batch_id, pages=pages)
    assert service.restore(batch_id)["status"] == "neu"
    assert (inbox / "alt.pdf").exists()


def test_image_scan_is_converted(folders):
    inbox, _arch = folders
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((60, 100), "Kassenbon", fontsize=14)
    pix = page.get_pixmap(dpi=100)
    img = inbox / "bon.png"
    pix.save(img)
    batch_id = service.register(img)
    service.analyze(batch_id)
    b = db.get(batch_id)
    assert b["status"] == "bereit"
    assert b["work_path"].endswith(".pdf")
    assert b["page_count"] == 1


def test_worker_picks_up_stable_files(folders, monkeypatch):
    from bob import worker as worker_mod
    inbox, _ = folders
    make_letter_pdf(inbox / "neu.pdf", [letter_first_page("A", "01.02.2025")])
    (inbox / "notiz.txt").write_text("kein Scan")
    w = worker_mod.Worker()
    monkeypatch.setattr(worker_mod, "STABLE_SECONDS", 0)
    w.scan_inbox()             # erster Blick: Größe merken
    assert db.list_batches() == []
    w.scan_inbox()             # unverändert: aufnehmen
    w.scan_inbox()             # schon aktiv: nicht doppelt
    batches = db.list_batches()
    assert [b["filename"] for b in batches] == ["neu.pdf"]


@pytest.mark.skipif(not SAMPLE.exists(), reason="echter Beispiel-Scan fehlt")
def test_real_sample_end_to_end(folders):
    inbox, arch = folders
    scan = inbox / SAMPLE.name
    shutil.copy(SAMPLE, scan)
    batch_id = service.register(scan)
    service.analyze(batch_id)
    b = db.get(batch_id)
    assert len(b["docs"]) == 12
    for key in b["docs"]:
        service.set_fields(batch_id, key, {"subject": f"Test {key}", "category": "Arbeit", "sender": "Testabsender"})
    _b, errors = service.file_all(batch_id)
    assert errors == {}
    files = sorted((arch / "Arbeit" / "Testabsender").glob("*.pdf"))
    assert len(files) == 12
    with pymupdf.open(next(f for f in files if f.name.endswith("Test 22.pdf"))) as doc:
        assert doc.page_count == 3                       # Bezügemitteilung Nr. 2: Seiten 23–25
        assert "Bezügemitteilung" in doc[0].get_text()   # Textebene des Scanners bleibt erhalten
    assert not scan.exists()
