from pathlib import Path

import pymupdf
import pytest

from bob import config, db

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "testdaten" / "2026-12-15-15-52-38-01.pdf"


@pytest.fixture(autouse=True)
def isolated_data_dir(tmp_path, monkeypatch):
    """Jeder Test bekommt eigene Programmdaten (Datenbank, Einstellungen)."""
    monkeypatch.setenv("BOB_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BOB_VENDOR_DIR", str(tmp_path / "kein-vendor"))  # Tests nutzen nie die echte KI
    db.close()
    config.reset_cache()
    yield
    db.close()
    config.reset_cache()


@pytest.fixture
def folders(tmp_path):
    inbox, arch = tmp_path / "Eingang", tmp_path / "Archiv"
    inbox.mkdir()
    arch.mkdir()
    s = config.Settings(inbox_dir=str(inbox), archive_dir=str(arch))
    config.save(s)
    return inbox, arch


def make_letter_pdf(path: Path, pages: list[list[tuple]]) -> Path:
    """PDF mit Textzeilen an festen Positionen (x, y, Text[, Schriftgröße]) je Seite, A4."""
    doc = pymupdf.open()
    for lines in pages:
        page = doc.new_page(width=595, height=842)
        for x, y, text, *size in lines:
            page.insert_text((x, y), text, fontsize=size[0] if size else 10, fontname="helv")
    doc.save(path)
    doc.close()
    return path


def letter_first_page(sender: str, date: str, page_of: str | None = None) -> list[tuple[float, float, str]]:
    lines = [
        (60, 60, sender),
        (60, 140, f"{sender} · Musterweg 1 · 12345 Musterstadt"),
        (60, 160, "Herrn"),
        (60, 172, "Max Mustermann"),
        (60, 184, "Beispielstr. 5"),
        (60, 196, "54321 Beispielstadt"),
        (400, 200, f"Musterstadt, den {date}"),
        (60, 280, "Ihre Rechnung"),
        (60, 320, "Sehr geehrter Herr Mustermann,"),
        (60, 340, "anbei erhalten Sie die Unterlagen zu Ihrem Vertrag."),
    ]
    if page_of:
        lines.append((270, 820, page_of))
    return lines


def follow_page(page_of: str | None = None, closing: bool = False) -> list[tuple[float, float, str]]:
    lines = [(60, 100, "Weitere Erläuterungen zu den Positionen der Abrechnung."),
             (60, 120, "Die Beträge wurden wie vereinbart berechnet.")]
    if closing:
        lines.append((60, 400, "Mit freundlichen Grüßen"))
    if page_of:
        lines.append((270, 820, page_of))
    return lines
