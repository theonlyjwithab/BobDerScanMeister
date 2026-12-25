"""Texterkennung für Scans ohne Textebene (braucht das Sprachpaket in vendor/tesseract)."""
from pathlib import Path

import pymupdf
import pytest

from bob import db, service
from bob.analysis import ocr
from tests.conftest import ROOT, follow_page, letter_first_page, make_letter_pdf

TESSDATA = ROOT / "vendor" / "tesseract" / "tessdata"
pytestmark = pytest.mark.skipif(not (TESSDATA / "deu.traineddata").exists(),
                                reason="Sprachpaket fehlt (python -m tools.fetch_vendor)")


@pytest.fixture(autouse=True)
def tessdata(monkeypatch):
    monkeypatch.setenv("TESSDATA_PREFIX", str(TESSDATA))
    ocr.reset_cache()
    yield
    ocr.reset_cache()


def image_only(text_pdf: Path, out: Path, rotations: dict[int, int]) -> Path:
    """Textseiten als reine Bilder (wie ein Scan ohne Texterkennung), ggf. gedreht eingelegt."""
    with pymupdf.open(text_pdf) as src, pymupdf.open() as img:
        for i, page in enumerate(src):
            page.set_rotation(rotations.get(i, 0))
            pix = page.get_pixmap(dpi=200, colorspace=pymupdf.csGRAY)
            p = img.new_page(width=page.rect.width, height=page.rect.height)
            p.insert_image(p.rect, pixmap=pix)
        img.save(out)
    return out


def test_quality_separates_text_from_garbage():
    assert ocr.quality("Sehr geehrter Herr Mustermann, anbei die Rechnung vom 03.02.2025".split()) > 0.8
    assert ocr.quality("'ue8 ,uuewJa}snW JJaH Ja}JYa3 JyaS".split()) < 0.5


@pytest.mark.parametrize("turned", [180, 90])
def test_scan_without_text_becomes_searchable(tmp_path, folders, turned):
    inbox, arch = folders
    text_pdf = make_letter_pdf(tmp_path / "text.pdf", [
        letter_first_page("Stadtwerke", "03.02.2025", "Seite 1 von 2"),
        follow_page("Seite 2 von 2", closing=True),
    ])
    scan = image_only(text_pdf, inbox / "scan.pdf", {1: turned})  # Seite 2 falsch herum eingelegt
    original = scan.read_bytes()

    batch_id = service.register(scan)
    service.analyze(batch_id)
    b = db.get(batch_id)
    assert b["status"] == db.BEREIT, b["error"]
    assert all(p["ocr_done"] for p in b["pages"])
    assert scan.read_bytes() == original                     # Original unverändert
    assert Path(b["work_path"]).parent == service.work_dir()  # Textebene in der Arbeitskopie
    assert b["layout"][1]["rotate"] == (360 - turned) % 360  # Leserichtung erkannt
    assert len(b["docs"]) == 1                                # "Seite 2 von 2" trotz OCR erkannt
    doc = next(iter(b["docs"].values()))
    assert doc["date"] == "2025-02-03"

    key = next(iter(b["docs"]))
    service.set_fields(batch_id, key, {"subject": "Abrechnung", "category": "Wohnen", "sender": "Stadtwerke"})
    service.file_doc(batch_id, key)
    out = arch / "Wohnen" / "Stadtwerke" / "250203 Abrechnung.pdf"
    with pymupdf.open(out) as filed:
        assert filed[0].search_for("Musterweg")
        assert filed[1].rotation == (360 - turned) % 360
        assert filed[1].search_for("Erläuterungen")
    b = db.get(batch_id)
    assert b["status"] == db.ABGELEGT
    assert not (service.work_dir() / f"{batch_id}.pdf").exists()  # Arbeitskopie aufgeräumt
