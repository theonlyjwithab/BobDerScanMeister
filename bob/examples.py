"""Abgelegte Dokumente als Beispiele für die KI (Few-Shot).

Beim Ablegen wird der Anfang der ersten Seite mit den endgültigen Feldern gespeichert. Fragt Bob
die KI, bekommt sie die ähnlichsten Beispiele mit: so übernimmt sie Schreibweisen der Absender,
die gewählte Kategorie und den Stil der Betreffs. Alles bleibt in der lokalen Datenbank.
"""
from __future__ import annotations

import json
import re
from datetime import datetime

from bob import db, similarity

EXCERPT_CHARS = 450   # pro Beispiel; drei Beispiele verlängern die Anfrage um ca. 400 Wörter
KEEP = 500            # so viele Beispiele aufheben (die neuesten)
MIN_SIMILARITY = 0.05

SCHEMA = """
CREATE TABLE IF NOT EXISTS examples (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    excerpt   TEXT NOT NULL,
    words     TEXT NOT NULL,
    sender    TEXT NOT NULL,
    category  TEXT NOT NULL,
    subject   TEXT NOT NULL,
    created   TEXT NOT NULL
);
"""


def _conn():
    c = db.conn()
    c.executescript(SCHEMA)
    return c


def excerpt(text: str, limit: int = EXCERPT_CHARS) -> str:
    t = re.sub(r"[ \t]+", " ", text or "")
    t = re.sub(r"\n\s*\n+", "\n", t).strip()
    return t[:limit]


def add(first_page_text: str, sender: str, category: str, subject: str) -> int | None:
    """Beispiel speichern; liefert seine Nummer (zum Zurücknehmen)."""
    ex = excerpt(first_page_text)
    if not ex or not sender:
        return None
    words = similarity.features(first_page_text)["words"]
    with db._lock:
        c = _conn()
        cur = c.execute("INSERT INTO examples (excerpt, words, sender, category, subject, created) VALUES (?, ?, ?, ?, ?, ?)",
                  (ex, json.dumps(words, ensure_ascii=False), sender, category, subject,
                   datetime.now().isoformat(timespec="seconds")))
        c.execute("DELETE FROM examples WHERE id NOT IN (SELECT id FROM examples ORDER BY id DESC LIMIT ?)", (KEEP,))
        c.commit()
        return int(cur.lastrowid)


def remove(example_id: int) -> None:
    with db._lock:
        _conn().execute("DELETE FROM examples WHERE id = ?", (example_id,))
        db.conn().commit()


def similar(text: str, limit: int = 3) -> list[dict]:
    """Die ähnlichsten abgelegten Beispiele zum Text."""
    with db._lock:
        rows = _conn().execute("SELECT excerpt, words, sender, category, subject FROM examples ORDER BY id DESC").fetchall()
    cands = [{"excerpt": ex, "words": json.loads(w), "sender": se, "category": ca, "subject": su}
             for ex, w, se, ca, su in rows]
    return rank(text, cands, limit)


def rank(text: str, candidates: list[dict], limit: int = 3) -> list[dict]:
    """Nach Wort-Überschneidung sortiert, höchstens eins je Absender und Betreff."""
    words = set(similarity.features(text)["words"])
    if not words:
        return []
    scored = []
    for e in candidates:
        other = set(e["words"])
        value = len(words & other) / len(words | other) if words | other else 0.0
        if value >= MIN_SIMILARITY:
            scored.append((value, e))
    scored.sort(key=lambda x: -x[0])
    out, seen = [], set()
    for _v, e in scored:
        key = (e["sender"].lower(), e["subject"].lower())
        if key in seen:
            continue
        seen.add(key)
        out.append({k: e[k] for k in ("excerpt", "sender", "category", "subject")})
        if len(out) == limit:
            break
    return out


def count() -> int:
    with db._lock:
        return int(_conn().execute("SELECT COUNT(*) FROM examples").fetchone()[0])
