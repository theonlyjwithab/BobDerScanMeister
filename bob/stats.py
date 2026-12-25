"""Kennzahlen für die Statistik-Seite: was Bob und du schon geschafft habt.

Alles wird aus den Stapeln in der Datenbank berechnet (keine eigene Tabelle). Schätzwerte
(Zeit, Papier) beruhen auf den Annahmen unten und werden in der Oberfläche als solche benannt.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, timedelta
from typing import Any

FIELDS = ("date", "subject", "category", "sender")

# Annahmen für die Schätzungen
MINUTES_PER_DOC = 3          # Sichten, benennen und einsortieren von Hand
SHEET_MM = 0.1               # Dicke eines Blatts Normalpapier (80 g/m²)
SHEETS_PER_BINDER = 500      # Aktenordner mit 8 cm Rücken

MILESTONES = (1, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000, 25000)
RECENT = 20                  # „zuletzt“: so viele zuletzt abgelegte Dokumente
HEATMAP_DAYS = 371           # 53 Wochen


def compute(batches: list[dict[str, Any]], today: date, archive_indexed: int = 0) -> dict[str, Any]:
    filed: list[dict[str, Any]] = []
    open_docs = open_batches = blank_removed = 0
    split_decisions = split_corrected = 0

    for b in batches:
        docs = list((b.get("docs") or {}).values())
        layout = b.get("layout") or []
        done = [d for d in docs if d.get("filed")]
        filed.extend(done)
        if b.get("status") == "bereit":
            n = sum(1 for d in docs if not d.get("filed"))
            open_docs += n
            open_batches += 1 if n else 0
        if done:
            blank_removed += sum(1 for e in layout if e.get("blank"))
        if b.get("status") == "abgelegt":
            # Jede Inhaltsseite nach der ersten ist eine Entscheidung „trennen oder nicht“
            content = [e for e in layout if not e.get("blank")]
            split_decisions += max(0, len(content) - 1)
            split_corrected += sum(1 for e in layout if e.get("user"))

    filed.sort(key=lambda d: d.get("filed_at") or "")
    pages = sum(len(d.get("pages") or []) for d in filed)
    days = Counter((d.get("filed_at") or "")[:10] for d in filed if d.get("filed_at"))

    return {
        "filed_docs": len(filed),
        "filed_pages": pages,
        "blank_removed": blank_removed,
        "first_filed": (filed[0].get("filed_at") or "")[:10] if filed else None,
        "archive_indexed": archive_indexed,
        "open_docs": open_docs,
        "open_batches": open_batches,
        "estimate": {
            "minutes_per_doc": MINUTES_PER_DOC,
            "minutes_saved": len(filed) * MINUTES_PER_DOC,
            "stack_cm": round(pages * SHEET_MM / 10, 1),
            "binders": round(pages / SHEETS_PER_BINDER, 2),
            "sheets_per_binder": SHEETS_PER_BINDER,
        },
        "week": _weeks(days, today),
        "milestone": _milestone(len(filed)),
        "days": {k: v for k, v in days.items() if k >= (today - timedelta(days=HEATMAP_DAYS)).isoformat()},
        "accuracy": _accuracy(filed, split_decisions, split_corrected),
        "categories": Counter(d.get("category") or "Ohne Kategorie" for d in filed).most_common(),
        "senders": Counter(d.get("sender") for d in filed if d.get("sender")).most_common(6),
    }


def _weeks(days: Counter, today: date) -> dict[str, int]:
    monday = today - timedelta(days=today.weekday())
    def total(start: date) -> int:
        return sum(days.get((start + timedelta(days=i)).isoformat(), 0) for i in range(7))
    return {"this": total(monday), "last": total(monday - timedelta(days=7))}


def _milestone(n: int) -> dict[str, Any]:
    reached = [m for m in MILESTONES if m <= n]
    nxt = next((m for m in MILESTONES if m > n), None)
    return {"reached": reached[-1] if reached else 0, "next": nxt, "all": list(MILESTONES)}


def _accuracy(filed: list[dict[str, Any]], decisions: int, corrected: int) -> dict[str, Any]:
    """Wie oft Bobs Vorschlag unverändert abgelegt wurde (je Feld, und ganze Dokumente)."""
    def untouched(docs: list[dict[str, Any]]) -> int:
        return sum(1 for d in docs if not d.get("edited"))
    fields = {f: sum(1 for d in filed if f not in (d.get("edited") or [])) for f in FIELDS}
    recent = filed[-RECENT:]
    ki = sum(1 for d in filed for f in FIELDS
             if (d.get("hints") or {}).get(f) == "KI" and f not in (d.get("edited") or []))
    return {
        "total": len(filed),
        "fields": fields,
        "untouched": untouched(filed),
        "recent_total": len(recent),
        "recent_untouched": untouched(recent),
        "splits": {"total": decisions, "kept": max(0, decisions - corrected)},
        "ki_fields": ki,
    }
