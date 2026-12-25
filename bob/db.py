"""SQLite-Datenbank: Stapel (Scan-Dateien) mit Seitenanalyse, Layout und Dokumentfeldern."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from bob import config

# Status eines Stapels
NEU, ANALYSE, BEREIT, ABGELEGT, VERWORFEN, FEHLER = "neu", "analyse", "bereit", "abgelegt", "verworfen", "fehler"
ACTIVE = (NEU, ANALYSE, BEREIT, FEHLER)

SCHEMA = """
CREATE TABLE IF NOT EXISTS batches (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source_path TEXT NOT NULL,     -- Originaldatei (Eingang bzw. nach Ablage: Verarbeitet/)
    work_path   TEXT NOT NULL,     -- PDF, aus dem gelesen wird (bei Bildern: umgewandelte Kopie)
    filename    TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    status      TEXT NOT NULL,
    error       TEXT,
    page_count  INTEGER,
    scan_date   TEXT,              -- Rückfall-Datum (Änderungsdatum der Datei)
    pages_json  TEXT,              -- Seitenanalyse (PageInfo)
    layout_json TEXT,              -- pro Seite: blank, rotate, split_before, ...
    docs_json   TEXT,              -- Felder je Dokument, Schlüssel = erste Seite
    ki_pending  INTEGER NOT NULL DEFAULT 0,  -- offene Aufgaben für die lokale KI
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_batches_status ON batches(status);
CREATE INDEX IF NOT EXISTS idx_batches_sha ON batches(sha256);
"""

JSON_COLS = ("pages_json", "layout_json", "docs_json")

_lock = threading.RLock()
_conn: sqlite3.Connection | None = None


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def conn() -> sqlite3.Connection:
    global _conn
    with _lock:
        if _conn is None:
            path = config.data_dir() / "bob.sqlite"
            _conn = sqlite3.connect(path, check_same_thread=False)
            _conn.row_factory = sqlite3.Row
            _conn.execute("PRAGMA journal_mode=WAL")
            _conn.executescript(SCHEMA)
            cols = {r[1] for r in _conn.execute("PRAGMA table_info(batches)")}
            if "ki_pending" not in cols:  # Datenbank aus Meilenstein 1
                _conn.execute("ALTER TABLE batches ADD COLUMN ki_pending INTEGER NOT NULL DEFAULT 0")
                _conn.commit()
        return _conn


def close() -> None:
    global _conn
    with _lock:
        if _conn is not None:
            _conn.close()
            _conn = None


def _row(r: sqlite3.Row | None) -> dict[str, Any] | None:
    if r is None:
        return None
    d = dict(r)
    for c in JSON_COLS:
        d[c[:-5]] = json.loads(d.pop(c)) if d.get(c) else None
    return d


def create_batch(source: Path, work: Path, sha256: str, scan_date: str) -> int:
    with _lock:
        cur = conn().execute(
            "INSERT INTO batches (source_path, work_path, filename, sha256, status, scan_date, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (str(source), str(work), source.name, sha256, NEU, scan_date, _now(), _now()),
        )
        conn().commit()
        return int(cur.lastrowid)


def get(batch_id: int) -> dict[str, Any] | None:
    with _lock:
        return _row(conn().execute("SELECT * FROM batches WHERE id = ?", (batch_id,)).fetchone())


def list_batches(include_done: bool = True, status: str | None = None) -> list[dict[str, Any]]:
    q, params = "SELECT * FROM batches", ()
    if status:
        q, params = q + " WHERE status = ?", (status,)
    elif not include_done:
        q, params = q + f" WHERE status IN ({','.join('?' * len(ACTIVE))})", ACTIVE
    q += " ORDER BY id DESC"
    with _lock:
        rows = conn().execute(q, params).fetchall()
    return [_row(r) for r in rows]


def active_source_paths() -> set[str]:
    with _lock:
        rows = conn().execute(
            f"SELECT source_path FROM batches WHERE status IN ({','.join('?' * len(ACTIVE))})", ACTIVE
        ).fetchall()
    return {r[0] for r in rows}


def next_new() -> dict[str, Any] | None:
    with _lock:
        return _row(conn().execute("SELECT * FROM batches WHERE status = ? ORDER BY id LIMIT 1", (NEU,)).fetchone())


def next_ki() -> dict[str, Any] | None:
    with _lock:
        return _row(conn().execute(
            "SELECT * FROM batches WHERE status = ? AND ki_pending > 0 ORDER BY id LIMIT 1", (BEREIT,)).fetchone())


def ki_open_count() -> int:
    with _lock:
        r = conn().execute("SELECT COALESCE(SUM(ki_pending), 0) FROM batches WHERE status = ?", (BEREIT,)).fetchone()
    return int(r[0])


def find_by_sha(sha256: str, exclude_id: int) -> list[dict[str, Any]]:
    with _lock:
        rows = conn().execute(
            "SELECT * FROM batches WHERE sha256 = ? AND id != ? AND status != ?", (sha256, exclude_id, VERWORFEN)
        ).fetchall()
    return [_row(r) for r in rows]


def update(batch_id: int, **values: Any) -> None:
    if not values:
        return
    cols, params = [], []
    for k, v in values.items():
        if k in ("pages", "layout", "docs"):
            k, v = k + "_json", json.dumps(v, ensure_ascii=False)
        cols.append(f"{k} = ?")
        params.append(v)
    cols.append("updated_at = ?")
    params += [_now(), batch_id]
    with _lock:
        conn().execute(f"UPDATE batches SET {', '.join(cols)} WHERE id = ?", params)
        conn().commit()


def reset_stuck() -> None:
    """Nach einem Absturz: halb analysierte Stapel neu einreihen."""
    with _lock:
        conn().execute("UPDATE batches SET status = ? WHERE status = ?", (NEU, ANALYSE))
        conn().commit()
