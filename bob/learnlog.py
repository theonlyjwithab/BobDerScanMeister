"""Merkt sich je abgelegtem Dokument, was Bob daraus gelernt hat, damit es sich zurücknehmen lässt.

Pro Ablage ein Eintrag:
  input    alles, woraus gelernt wurde (siehe rules.learn_filed)
  change   betroffene Absender-Regeln vorher/nachher und neu gesperrte Merkmale
  effects  Vorschläge offener Dokumente, die sich dadurch geändert haben (alt/neu je Feld)
  example  Nummer des Beispiels für die KI

Zurücknehmen: Spätere Ablagen, die dieselben Regeln berühren, werden rückwärts abgewickelt, die eine Ablage
wird weggelassen, und die späteren werden erneut gelernt. So bleibt, was andere Dokumente bestätigt haben.
Wurden die betroffenen Regeln inzwischen von Hand geändert, bleibt alles, wie es ist.
"""
from __future__ import annotations

import copy
import json
from typing import Any

from bob import db, rules

KEEP = 2000  # so viele Ablagen aufheben (die neuesten)

SCHEMA = """
CREATE TABLE IF NOT EXISTS learn_log (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id  INTEGER NOT NULL,
    doc_key   TEXT NOT NULL,
    entry     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_learn_log_doc ON learn_log(batch_id, doc_key);
"""


def _conn():
    c = db.conn()
    c.executescript(SCHEMA)
    return c


def add(batch_id: int, key: str, entry: dict[str, Any]) -> None:
    with db._lock:
        c = _conn()
        c.execute("DELETE FROM learn_log WHERE batch_id = ? AND doc_key = ?", (batch_id, key))
        c.execute("INSERT INTO learn_log (batch_id, doc_key, entry) VALUES (?, ?, ?)",
                  (batch_id, key, json.dumps(entry, ensure_ascii=False)))
        c.execute("DELETE FROM learn_log WHERE id NOT IN (SELECT id FROM learn_log ORDER BY id DESC LIMIT ?)", (KEEP,))
        c.commit()


def get(batch_id: int, key: str) -> tuple[int, dict[str, Any]] | None:
    with db._lock:
        r = _conn().execute("SELECT id, entry FROM learn_log WHERE batch_id = ? AND doc_key = ?",
                            (batch_id, key)).fetchone()
    return (r[0], json.loads(r[1])) if r else None


def _touched(entry: dict) -> set[str]:
    """Regeln und Merkmale, die eine Ablage verändert hat."""
    change = entry["change"]
    return ({"r:" + rules._norm(r["name"]) for r in change["before"] + change["after"]}
            | {"i:" + i for i in change["blocked"]})


def _depends(entry: dict, touched: set[str]) -> bool:
    return bool(touched & (_touched(entry) | {"i:" + i for i in entry["input"]["identifiers"]}))


def take_back(entry_id: int, entry: dict[str, Any]) -> bool:
    """Regeln so herstellen, als wäre diese Ablage nie passiert. False: Regeln wurden von Hand geändert.

    Der Eintrag selbst wird in jedem Fall entfernt.
    """
    with db._lock:
        rows = _conn().execute("SELECT id, entry FROM learn_log WHERE id > ? ORDER BY id", (entry_id,)).fetchall()
    touched, later = _touched(entry), []
    for row_id, raw in rows:
        e = json.loads(raw)
        if _depends(e, touched):
            later.append((row_id, e))
            touched |= _touched(e)

    learned = copy.deepcopy(rules.load())
    ok = all(rules.revert(learned, e["change"]) for e in [*(e for _i, e in reversed(later)), entry])
    if ok:
        for _id, e in later:
            _rule, e["change"] = rules.learn_filed(learned, e["input"])
        rules.save(learned)
    with db._lock:
        c = _conn()
        c.execute("DELETE FROM learn_log WHERE id = ?", (entry_id,))
        if ok:
            c.executemany("UPDATE learn_log SET entry = ? WHERE id = ?",
                          [(json.dumps(e, ensure_ascii=False), i) for i, e in later])
        c.commit()
    return ok
