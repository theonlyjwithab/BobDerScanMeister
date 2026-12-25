"""Inhaltliche Ähnlichkeit von Dokumenten (Dubletten-Erkennung).

Gemessen am Beispiel-Stapel (12 Dokumente, davon 7 fast gleiche Lohnsteuerbescheinigungs-Formulare):

  Merkmal                     verschiedene Dokumente   derselbe Brief, 10 % OCR-Fehler
  Zahlen (>= 3 Zeichen)       höchstens 0,55           mindestens 0,88
  Wörter                      höchstens 0,86           mindestens 0,88

Zahlen (Beträge, Daten, Kunden- und Rechnungsnummern) unterscheiden gleiche Formulare zuverlässig.
Nur wenn zu wenige Zahlen da sind, wird über die Wörter mit strengerer Grenze verglichen.
"""
from __future__ import annotations

import re

NUM_THRESHOLD = 0.75
WORD_THRESHOLD = 0.92
MIN_NUMBERS = 6
MIN_WORDS = 15


def features(text: str) -> dict[str, list[str]]:
    toks = re.findall(r"[a-zäöüß]{2,}|\d+(?:[.,]\d+)*", text.lower())
    return {
        "nums": sorted({t for t in toks if t[0].isdigit() and len(t) >= 3}),
        "words": sorted({t for t in toks if not t[0].isdigit() and len(t) >= 4}),
    }


def _jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def compare(fa: dict, fb: dict) -> tuple[float, bool]:
    """(Ähnlichkeit 0..1, ist Dublette)."""
    na, nb = set(fa.get("nums", [])), set(fb.get("nums", []))
    if len(na) >= MIN_NUMBERS and len(nb) >= MIN_NUMBERS:
        v = _jaccard(na, nb)
        return v, v >= NUM_THRESHOLD
    wa, wb = set(fa.get("words", [])), set(fb.get("words", []))
    if len(wa) < MIN_WORDS or len(wb) < MIN_WORDS:
        return 0.0, False  # zu wenig Text für eine verlässliche Aussage
    v = _jaccard(wa, wb)
    return v, v >= WORD_THRESHOLD
