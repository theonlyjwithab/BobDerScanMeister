"""Zusammenführen übertragen: Der Nutzer führt Vorder- und Rückseite zusammen, gleich aufgebaute Seiten folgen.

Verglichen werden je Seite die Wortteile aus vier Buchstaben. Zahlen zählen nicht, sie ändern sich von Auszug zu
Auszug, und ein falsch gelesener Buchstabe entwertet nicht gleich das ganze Wort. Gemessen an nachgebildeten
Auszügen: gleichartige Seiten 0,46 bis 0,89 (mit 3 % falschen Buchstaben ab 0,31), andere Briefe höchstens 0,24.
Im Zweifel bleibt eine Trennung stehen: zwei falsch verbundene Dokumente fallen beim Prüfen weniger auf.
"""
from __future__ import annotations

import re

from bob.analysis import split
from bob.analysis.pages import PageInfo

FIRST_MIN = 0.30   # so ähnlich muss die erste Seite der ersten Seite des Vorbilds sein
FOLLOW_MIN = 0.25  # Folgeseiten haben oft wenig gemeinsamen Text
TOLERANCE = 0.05   # so viel darf eine Folgeseite eher der ersten Seite des Vorbilds ähneln
SPARSE = 8         # weniger verschiedene Wörter: fast leere Seite

REASON = "wie von dir zusammengeführt"


def _words(p: PageInfo) -> set[str]:
    return set(re.findall(r"[a-zäöüß]{4,}", p.text.lower()))


def _parts(words: set[str]) -> set[str]:
    return {w[i:i + 4] for w in words for i in range(len(w) - 3)}


def likeness(a: PageInfo, b: PageInfo) -> float:
    """0..1. Mittel aus Jaccard und Anteil an der kürzeren Seite (Auszüge sind verschieden voll)."""
    wa, wb = _words(a), _words(b)
    if len(wa) < SPARSE and len(wb) < SPARSE:
        return 1.0
    if not wa or not wb:
        return 0.0
    wa, wb = _parts(wa), _parts(wb)
    both = len(wa & wb)
    return (both / len(wa | wb) + both / min(len(wa), len(wb))) / 2


def _starts_document(p: PageInfo, model: PageInfo) -> bool:
    """Deutlicher Dokumentanfang, den die entsprechende Seite des Vorbilds nicht hat."""
    first = bool(p.pagenum and p.pagenum[0] == 1)
    model_first = bool(model.pagenum and model.pagenum[0] == 1)
    return (p.address and not model.address) or (first and not model_first)


def _matches(cand: list[PageInfo], model: list[PageInfo]) -> bool:
    if _starts_document(cand[0], model[0]) or likeness(cand[0], model[0]) < FIRST_MIN:
        return False
    for c, m in zip(cand[1:], model[1:]):
        to_own = likeness(c, m)
        if _starts_document(c, m) or to_own < FOLLOW_MIN or likeness(c, model[0]) > to_own + TOLERANCE:
            return False
    return True


def follow_example(layout: list[dict], pages: list[PageInfo], example: list[int], fixed: set[int],
                   start: int = 0) -> list[int]:
    """Dokumente ab Seite 'start' so zusammenführen wie das Vorbild (Seiten eines Dokuments).

    fixed: Seiten, die nicht angefasst werden (abgelegt oder vom Nutzer bearbeitet). Vom Nutzer gesetzte
    Trennungen bleiben. Kein Dokument wird länger als das Vorbild. Liefert die Seiten, vor denen eine Trennung wegfiel.
    """
    n, model = len(example), [pages[i] for i in example]
    if n < 2:
        return []
    joined: list[int] = []
    gs = split.groups(layout)
    k = 0
    while k < len(gs):
        cand, end = list(gs[k]), k + 1
        while len(cand) < n and end < len(gs):
            cand += gs[end]
            end += 1
        cuts = [g[0] for g in gs[k + 1:end]]
        if (len(cand) != n or cand[0] < start or set(cand) & (fixed | set(example))
                or any(layout[c].get("user") for c in cuts) or not _matches([pages[i] for i in cand], model)):
            k += 1
            continue
        for i in cand[1:]:
            e = layout[i]
            if e.get("ki") == "wartet":
                e["ki"] = None  # entschieden: die KI muss nicht mehr gefragt werden
            if i in cuts:
                # "hint": die gelernte Seitenzahl ändert die Stelle nicht noch einmal
                e.update(split_before=False, unsure=True, hint=True, reasons=[*e.get("reasons", []), REASON])
                joined.append(i)
        k = end
    return joined
