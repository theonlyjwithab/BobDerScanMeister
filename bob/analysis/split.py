"""Trennstellen finden: Zwischen zwei Inhaltsseiten wird bewertet, ob ein neues Dokument beginnt.

Positiver Wert = neues Dokument, negativer = Fortsetzung. Jede Bewertung hat Begründungen,
die die Oberfläche anzeigt.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from bob.analysis.pages import PageInfo

UNSURE_BELOW = 2.0  # |Wert| darunter: in der Vorschau als unsicher markieren


@dataclass
class Boundary:
    score: float
    split: bool
    reasons: list[str] = field(default_factory=list)

    @property
    def unsure(self) -> bool:
        return abs(self.score) < UNSURE_BELOW


def boundary(prev: PageInfo, cur: PageInfo, between: list[PageInfo]) -> Boundary:
    """prev/cur: aufeinanderfolgende Inhaltsseiten; between: Leerseiten dazwischen."""
    score = 0.0
    reasons: list[str] = []

    def add(value: float, reason: str) -> None:
        nonlocal score
        score += value
        reasons.append(f"{'+' if value > 0 else '−'}{abs(value):g} {reason}")

    # 1. Seitennummerierung
    if cur.pagenum:
        n, total = cur.pagenum
        if n == 1:
            add(6, "Seite 1" + (f" von {total}" if total else ""))
        else:
            add(-6, f"Seite {n}" + (f" von {total}" if total else ""))
    if prev.pagenum and prev.pagenum[1]:
        n, total = prev.pagenum
        if n == total:
            add(3, f"Vorseite ist letzte Seite ({n} von {total})")
        elif n < total and not cur.pagenum:
            add(-3, f"Vorseite ist Seite {n} von {total}")

    # 2. Fortlaufende Randnummer: Vergleich mit der direkt davorliegenden Seite (auch Leerseite)
    before = between[-1] if between else prev
    if before.stamp is not None and cur.stamp is not None:
        if cur.stamp == before.stamp + 1:
            add(-3, f"Randnummer fortlaufend ({before.stamp} → {cur.stamp})")
        else:
            add(3, f"Randnummer springt ({before.stamp} → {cur.stamp})")

    # 3. Briefanfang
    if cur.address:
        add(4, "Anschriftenfeld")
    else:
        add(-1, "kein Anschriftenfeld")
    if prev.closing:
        add(1, "Grußformel auf der Vorseite")

    # 4. Leerseite dazwischen (schwach: bei Duplex-Scans einseitiger Briefe normal)
    if between:
        add(0.5, "Leerseite dazwischen")

    return Boundary(score=score, split=score > 0, reasons=reasons)


def propose(pages: list[PageInfo]) -> list[dict]:
    """Vorschlag pro Seite: {'blank', 'rotate', 'split_before', 'score', 'unsure', 'reasons'}.

    split_before gilt nur für Inhaltsseiten; die erste Inhaltsseite beginnt immer ein Dokument.
    """
    result = [
        {"blank": p.blank, "rotate": p.rotation, "split_before": False, "score": None,
         "unsure": False, "reasons": []}
        for p in pages
    ]
    prev: PageInfo | None = None
    between: list[PageInfo] = []
    for p in pages:
        if p.blank:
            between.append(p)
            continue
        if prev is None:
            result[p.index]["split_before"] = True
        else:
            b = boundary(prev, p, between)
            result[p.index].update(split_before=b.split, score=b.score, unsure=b.unsure, reasons=b.reasons)
        prev, between = p, []
    return result


def groups(layout: list[dict]) -> list[list[int]]:
    """Seitenindizes je Dokument; Leerseiten zählen nicht dazu."""
    docs: list[list[int]] = []
    for i, p in enumerate(layout):
        if p["blank"]:
            continue
        if p["split_before"] or not docs:
            docs.append([])
        docs[-1].append(i)
    return docs


# --------------------------------------------------------------------------- Trennhinweise

LENGTH_HINT = 1.5  # Stimme der gelernten Seitenzahl: kippt nur unsichere Stellen


def apply_length_hints(layout: list[dict], typical) -> list[int]:
    """Gelernte Seitenzahl je Absender/Dokumenttyp als zusätzliche Stimme bei unsicheren Trennstellen.

    typical(gruppe) -> (seiten, begründung) | None, gruppe = Seitenindizes eines Dokuments.
    Ist ein Dokument länger als üblich, spricht das für eine Trennung nach der üblichen Länge;
    ist es kürzer, für die Fortsetzung auf der nächsten Seite. Jede Stelle wird höchstens einmal
    angepasst, vom Nutzer gesetzte Stellen nie. Liefert die geänderten Seitenindizes.
    """
    changed: list[int] = []
    i = 0
    for _ in range(2 * len(layout) + 2):  # jede Stelle höchstens einmal: endet sicher
        gs = groups(layout)
        if i >= len(gs):
            break
        g = gs[i]
        t = typical(g)
        idx, delta = None, 0.0
        if t:
            n, label = t
            if len(g) > n:
                idx, delta = g[n], LENGTH_HINT
            elif len(g) < n and i + 1 < len(gs):
                idx, delta = gs[i + 1][0], -LENGTH_HINT
        if idx is not None and _adjustable(layout[idx]):
            e = layout[idx]
            e["score"] = round(e["score"] + delta, 2)
            e["split_before"] = e["score"] > 0
            e["unsure"] = abs(e["score"]) < UNSURE_BELOW
            e["reasons"] = list(e.get("reasons", [])) + [f"{'+' if delta > 0 else '−'}{LENGTH_HINT:g} {label}"]
            e["hint"] = True
            changed.append(idx)
            continue  # dasselbe Dokument mit der neuen Aufteilung noch einmal prüfen
        i += 1
    return changed


def _adjustable(e: dict) -> bool:
    return (e.get("score") is not None and e.get("unsure") and not e.get("user")
            and not e.get("hint") and not e.get("blank"))
