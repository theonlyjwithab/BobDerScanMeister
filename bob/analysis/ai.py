"""KI-Aufgaben: Felder vorschlagen und unsichere Trennstellen entscheiden (lokal, llama.cpp)."""
from __future__ import annotations

import re

from bob.llm import LocalLLM
from bob.rules import only_sender

SYSTEM = (
    "Du hilfst dabei, eingescannte private Post (deutsche Briefe, Rechnungen, Bescheide, Kassenbons) "
    "abzulegen. Antworte ausschließlich mit dem verlangten JSON."
)

MAX_CHARS = 2500


def _clip(text: str, limit: int = MAX_CHARS, tail: bool = False) -> str:
    text = re.sub(r"[ \t]+", " ", text).strip()
    if len(text) <= limit:
        return text
    return text[-limit:] if tail else text[:limit]


def examples_block(examples: list[dict]) -> str:
    """Abgelegte, ähnliche Dokumente als Vorbild (Few-Shot)."""
    if not examples:
        return ""
    parts = ["Zur Orientierung: so wurden ähnliche Dokumente bisher abgelegt. Übernimm daraus Schreibweise "
             "und Stil, aber nur, was auch zu DIESEM Dokument passt (anderer Absender, anderes Jahr usw. beachten)."]
    for n, e in enumerate(examples, 1):
        # Alte Ablagen mit dem Absender als Betreff sind dafür kein Vorbild
        subject = "" if only_sender(e["subject"], [e["sender"]]) else f", betreff: {e['subject']!r}"
        parts.append(f"""Beispiel {n}:
<<<
{_clip(e["excerpt"], 600)}
>>>
-> absender: {e["sender"]!r}, kategorie: {e["category"]!r}{subject}""")
    return "\n\n".join(parts) + "\n\n"


def suggest_fields(llm: LocalLLM, text: str, categories: list[str], known_senders: list[str],
                   rules: dict[str, str], examples: list[dict] | None = None) -> dict[str, str]:
    """Absender, Kategorie und Betreff für ein Dokument. rules: bisherige Vorschläge der Regeln;
    examples: ähnliche abgelegte Dokumente (siehe bob.examples)."""
    known = ", ".join(known_senders[:60]) or "(noch keine)"
    hint = ", ".join(f"{k}={v!r}" for k, v in rules.items() if v) or "(keine)"
    user = f"""Bestimme für das folgende Dokument:
- absender: Organisation oder Person, die das Dokument verschickt oder ausgestellt hat. Kurz, ohne Adresse
  und ohne Abteilung. Der Empfänger (Anschriftenfeld mit "Frau"/"Herrn") ist NICHT der Absender.
  Passt ein bekannter Absender, verwende genau dessen Schreibweise. Bei Kassenbons: der Händler.
- kategorie: genau eine aus: {", ".join(categories)}
- betreff: 2 bis 5 Wörter, worum es geht, z. B. "Stromabrechnung 2025", "Kündigung Mobilfunkvertrag",
  "Kfz-Versicherung Beitrag 2024". Kein Datum im Format TT.MM.JJJJ. Bei Kassenbons: der teuerste Artikel.
  Der Betreff nennt das Thema, NIE nur den Absender oder einen Teil seines Namens: bei einem Brief der
  Telekom also nicht "Telekom", sondern z. B. "Mobilfunkrechnung" oder "Vertragsverlängerung".

Bekannte Absender: {known}
Vorschlag der Regeln (kann falsch oder leer sein): {hint}

{examples_block(examples or [])}Dokumenttext:
<<<
{_clip(text)}
>>>"""
    schema = {
        "type": "object",
        "properties": {
            "absender": {"type": "string"},
            "kategorie": {"type": "string", "enum": categories},
            "betreff": {"type": "string"},
        },
        "required": ["absender", "kategorie", "betreff"],
        "additionalProperties": False,
    }
    res = llm.chat_json(SYSTEM, user, schema, max_tokens=120)
    out = {
        "sender": _tidy(res.get("absender", ""), 60),
        "category": res.get("kategorie", "") if res.get("kategorie") in categories else "",
        "subject": _tidy(res.get("betreff", ""), 60),
    }
    words = out["subject"].split()
    if len(words) > 6:
        out["subject"] = " ".join(words[:5])
    return out


def same_document(llm: LocalLLM, prev_text: str, next_text: str) -> bool:
    """Gehört die nächste Seite zum selben Dokument wie die vorige?"""
    user = f"""Zwei aufeinanderfolgende eingescannte Seiten. Gehört Seite B zum selben Dokument wie Seite A
(Fortsetzung, Anlage, Rückseite), oder beginnt mit Seite B ein neues Dokument (neuer Brief, andere
Rechnung, anderer Absender)?

Ende von Seite A:
<<<
{_clip(prev_text, 1200, tail=True)}
>>>

Anfang von Seite B:
<<<
{_clip(next_text, 1200)}
>>>"""
    schema = {
        "type": "object",
        "properties": {"selbes_dokument": {"type": "boolean"}},
        "required": ["selbes_dokument"],
        "additionalProperties": False,
    }
    return bool(llm.chat_json(SYSTEM, user, schema, max_tokens=20).get("selbes_dokument"))


def _tidy(s: str, limit: int) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip(" \"'.,;:")
    return s[:limit].strip()
