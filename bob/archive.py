"""Ablage: Dateinamen bilden, Dokument-PDFs schreiben, Originale wegräumen.

Grundsatz: Es wird nie etwas überschrieben. os.rename schlägt unter Windows fehl, wenn das
Ziel existiert. Das nutzen wir für eine atomare Ablage ohne Überschreiben.
"""
from __future__ import annotations

import os
import re
import shutil
from datetime import date, datetime
from pathlib import Path

import pymupdf

INVALID = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
PROCESSED_DIR = "Verarbeitet"
DISCARDED_DIR = "Verworfen"


class FilingError(Exception):
    pass


def clean_part(text: str, max_len: int = 80) -> str:
    """Text als Datei-/Ordnernamen-Bestandteil: unzulässige Zeichen raus, Umlaute bleiben."""
    t = INVALID.sub(" ", text or "")
    t = re.sub(r"\s+", " ", t).strip().strip(".").strip()
    if len(t) > max_len:
        t = t[:max_len].rstrip(" .")
    if t.upper() in RESERVED:
        t = f"_{t}"
    return t


def parse_date(text: str) -> date:
    """Datum eines Dokuments: 2026-03-14, 2026-03 oder 2026 (dann der erste Tag davon)."""
    m = re.fullmatch(r"(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?", text or "", re.ASCII)
    if not m:
        raise ValueError(f"Ungültiges Datum: {text!r}")
    return date(int(m[1]), int(m[2] or 1), int(m[3] or 1))


def filename(doc_date: str, subject: str) -> str:
    """'260314 Betreff.pdf'; ohne Tag oder Monat im Dokument nur '2603 …' oder '26 …'."""
    parse_date(doc_date)
    return f"{doc_date.replace('-', '')[2:]} {clean_part(subject)}.pdf"


def target_dir(archive_dir: str | Path, category: str, sender: str) -> Path:
    return Path(archive_dir) / clean_part(category) / clean_part(sender)


def validate(fields: dict) -> dict[str, str]:
    """Fehlermeldungen je Feld; leer = ablagebereit."""
    errors: dict[str, str] = {}
    try:
        parse_date(fields.get("date") or "")
    except ValueError:
        errors["date"] = "Datum fehlt"
    for key, label in (("subject", "Betreff"), ("category", "Kategorie"), ("sender", "Absender")):
        if not clean_part(fields.get(key) or ""):
            errors[key] = f"{label} fehlt"
    return errors


def preview_path(archive_dir: str, fields: dict) -> str | None:
    if validate(fields) or not archive_dir:
        return None
    d = target_dir(archive_dir, fields["category"], fields["sender"])
    return str(d / filename(fields["date"], fields["subject"]))


def _place(tmp: Path, target: Path) -> Path:
    """tmp nach target verschieben, ohne zu überschreiben; bei Namensgleichheit ' (2)' usw."""
    stem, suffix = target.stem, target.suffix
    for n in range(1, 1000):
        candidate = target if n == 1 else target.with_name(f"{stem} ({n}){suffix}")
        if candidate.exists():
            continue
        try:
            os.rename(tmp, candidate)
            return candidate
        except FileExistsError:
            continue
    raise FilingError(f"Kein freier Dateiname für {target}")


def file_document(work_pdf: str | Path, pages: list[int], rotations: dict[int, int], fields: dict,
                  archive_dir: str | Path) -> Path:
    errors = validate(fields)
    if errors:
        raise FilingError(", ".join(errors.values()))
    if not archive_dir or not Path(archive_dir).is_dir():
        raise FilingError("Archivordner ist nicht eingerichtet oder nicht erreichbar")
    if not pages:
        raise FilingError("Dokument hat keine Seiten")
    folder = target_dir(archive_dir, fields["category"], fields["sender"])
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / filename(fields["date"], fields["subject"])
    tmp = folder / f".{os.getpid()}-{datetime.now():%H%M%S%f}.bobtmp"

    with pymupdf.open(work_pdf) as src, pymupdf.open() as out:
        for idx in pages:
            # insert_pdf übernimmt Scan-Bild und Textebene unverändert (durchsuchbar bleibt durchsuchbar)
            out.insert_pdf(src, from_page=idx, to_page=idx)
            rot = rotations.get(idx, 0) % 360
            if rot:
                page = out[-1]
                page.set_rotation((page.rotation + rot) % 360)
        out.set_metadata({
            "title": fields["subject"].strip(),
            "author": fields["sender"].strip(),
            "subject": fields["subject"].strip(),
            "keywords": fields["category"].strip(),
            "creator": "BobDerScanmeister",
            "producer": "BobDerScanmeister",
            "creationDate": "D:" + fields["date"].replace("-", "") + ("000000" if len(fields["date"]) == 10 else ""),  # PDF erlaubt auch nur Jahr oder Monat
            "modDate": pymupdf.get_pdf_now(),
        })
        out.save(tmp, garbage=3, deflate=True)
    try:
        return _place(tmp, target)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def move_original(source: str | Path, inbox_dir: str | Path, subdir: str = PROCESSED_DIR) -> Path:
    """Original nach <Eingang>/Verarbeitet/YYYY-MM/ (bzw. Verworfen/) verschieben."""
    dest_dir = Path(inbox_dir) / subdir / f"{datetime.now():%Y-%m}"
    dest_dir.mkdir(parents=True, exist_ok=True)
    return _move_unique(Path(source), dest_dir)


def move_back(source: str | Path, inbox_dir: str | Path) -> Path:
    """Verworfenes Original zurück in den Eingangsordner (ohne zu überschreiben)."""
    return _move_unique(Path(source), Path(inbox_dir))


def fingerprint(path: Path) -> list[int]:
    """Größe und Änderungszeit: daran erkennt Bob, ob ein abgelegtes PDF seitdem verändert wurde."""
    st = path.stat()
    return [st.st_size, st.st_mtime_ns]


def set_aside(filed: Path, inbox_dir: str | Path) -> Path:
    """Abgelegtes PDF nach <Eingang>/Verworfen/YYYY-MM/ räumen; Archiv und Eingang dürfen auf zwei Laufwerken liegen."""
    dest_dir = Path(inbox_dir) / DISCARDED_DIR / f"{datetime.now():%Y-%m}"
    dest_dir.mkdir(parents=True, exist_ok=True)
    for n in range(1, 1000):
        dest = dest_dir / (filed.name if n == 1 else f"{filed.stem} ({n}){filed.suffix}")
        if not dest.exists():
            return Path(shutil.move(str(filed), str(dest)))
    raise FilingError(f"Kein freier Dateiname in {dest_dir}")


def _move_unique(source: Path, dest_dir: Path) -> Path:
    stem, suffix = source.stem, source.suffix
    for n in range(1, 1000):
        dest = dest_dir / (source.name if n == 1 else f"{stem} ({n}){suffix}")
        if dest.exists():
            continue
        try:
            os.rename(source, dest)
            return dest
        except FileExistsError:
            continue
    raise FilingError(f"Kein freier Dateiname in {dest_dir}")


def known_senders(archive_dir: str | Path) -> dict[str, list[str]]:
    """Vorhandene Absender-Ordner je Kategorie (für Autovervollständigung)."""
    result: dict[str, list[str]] = {}
    root = Path(archive_dir) if archive_dir else None
    if not root or not root.is_dir():
        return result
    for cat in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        result[cat.name] = sorted(p.name for p in cat.iterdir() if p.is_dir() and not p.name.startswith("."))
    return result
