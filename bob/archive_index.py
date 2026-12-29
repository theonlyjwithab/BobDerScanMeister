"""Index aller PDFs im Archiv (auch solcher, die nicht von Bob abgelegt wurden) für die Dubletten-Suche."""
from __future__ import annotations

import json
import logging
from pathlib import Path

import pymupdf

from bob import db, similarity

log = logging.getLogger("bob")

MAX_PAGES = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS archive_files (
    path      TEXT PRIMARY KEY,
    mtime     REAL NOT NULL,
    size      INTEGER NOT NULL,
    features  TEXT NOT NULL
);
"""


def _conn():
    c = db.conn()
    c.executescript(SCHEMA)
    return c


def pdf_text(path: Path) -> str:
    with pymupdf.open(path) as doc:
        return "\n".join(doc[i].get_text() for i in range(min(doc.page_count, MAX_PAGES)))


def add(path: Path, text: str | None = None) -> None:
    """Datei in den Index aufnehmen (nach der Ablage aufgerufen, Text ist dann schon bekannt)."""
    st = path.stat()
    feats = similarity.features(text if text is not None else pdf_text(path))
    with db._lock:
        _conn().execute("INSERT OR REPLACE INTO archive_files (path, mtime, size, features) VALUES (?, ?, ?, ?)",
                        (str(path), st.st_mtime, st.st_size, json.dumps(feats, ensure_ascii=False)))
        db.conn().commit()


def remove(path: str | Path) -> None:
    with db._lock:
        _conn().execute("DELETE FROM archive_files WHERE path = ?", (str(path),))
        db.conn().commit()


def refresh(archive_dir: str, should_stop=lambda: False) -> int:
    """Index mit dem Archivordner abgleichen. Liefert die Anzahl neu gelesener Dateien."""
    root = Path(archive_dir) if archive_dir else None
    if not root or not root.is_dir():
        return 0
    with db._lock:
        known = {r[0]: (r[1], r[2]) for r in _conn().execute("SELECT path, mtime, size FROM archive_files")}
    seen, read = set(), 0
    for path in root.rglob("*.pdf"):
        if should_stop():
            return read
        if any(part.startswith(".") for part in path.relative_to(root).parts):
            continue
        key = str(path)
        seen.add(key)
        try:
            st = path.stat()
            if known.get(key) == (st.st_mtime, st.st_size):
                continue
            add(path)
            read += 1
        except Exception as e:  # noqa: BLE001 – kaputte PDFs im Archiv überspringen
            log.warning("Archiv-Index: %s übersprungen (%s)", path, e)
    gone = [k for k in known if k not in seen and k.startswith(str(root))]
    if gone:
        with db._lock:
            _conn().executemany("DELETE FROM archive_files WHERE path = ?", [(k,) for k in gone])
            db.conn().commit()
    if read:
        log.info("Archiv-Index: %s Dateien gelesen", read)
    return read


def find_duplicates(text: str, limit: int = 3) -> list[dict]:
    """Archivdateien, die inhaltlich demselben Dokument entsprechen."""
    feats = similarity.features(text)
    with db._lock:
        rows = _conn().execute("SELECT path, features FROM archive_files").fetchall()
    hits = []
    for path, f in rows:
        value, dup = similarity.compare(feats, json.loads(f))
        if dup:
            hits.append({"path": path, "similarity": round(value, 2)})
    return sorted(hits, key=lambda h: -h["similarity"])[:limit]


def count() -> int:
    with db._lock:
        return int(_conn().execute("SELECT COUNT(*) FROM archive_files").fetchone()[0])
