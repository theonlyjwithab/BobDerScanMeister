"""Gelernte Regeln: aus den Korrekturen beim Ablegen.

Pro Absender (Name = Ordnername im Archiv):
  aliases      Schreibweisen, die die Erkennung geliefert hat ("LfF", "Landesamt für Finanzen (LfF)")
  identifiers  eindeutige Merkmale aus Briefkopf/Fußzeile: Webadresse, IBAN, USt-IdNr., Gläubiger-ID
  category     zuletzt gewählte Kategorie
  subjects     Betreff-Vorlage je Dokumenttyp, z. B. {"Gehaltsabrechnung": "Gehaltsabrechnung {zeitraum}"}
  pages        Seitenzahlen der zuletzt abgelegten Dokumente je Dokumenttyp, z. B. {"Bezügemitteilung": [2, 2, 2]}.
               Sind sie sich einig, hilft das bei unsicheren Trennstellen ("meist 2 Seiten").
  dates        im Scan markiertes Datum je Dokumenttyp: Beschriftung, Genauigkeit und ungefähre Stelle,
               z. B. {"Kontoauszug": {"label": "erstellt am", ...}} (siehe analysis/marks.py)

Ein Merkmal, das bei zwei verschiedenen Absendern auftaucht (z. B. die eigene IBAN), wird gesperrt.
Gespeichert in <Programmdaten>/rules.yaml, lesbar und von Hand änderbar.
"""
from __future__ import annotations

import os
import re
import threading
from dataclasses import asdict, dataclass, field
from difflib import SequenceMatcher

import yaml

from bob import config

ANY_TYPE = "*"           # Vorlage für Dokumente ohne erkannten Dokumenttyp
ANY_TYPE_MIN_COUNT = 2   # ... gilt erst, wenn sie zweimal gleich gewählt wurde
ESTABLISHED = 5          # ab so vielen Ablagen übernimmt eine einzelne Korrektur den Absender nicht mehr
OCR_KEY_MIN = 6          # kürzere Namen müssen genau stimmen
PAGES_KEEP = 10          # so viele Seitenzahlen je Dokumenttyp merken
PAGES_MIN = 3            # erst ab so vielen Ablagen ...
PAGES_SHARE = 0.8        # ... und wenn so viele davon gleich lang waren, gilt eine Länge als typisch

RE_DOMAIN = re.compile(r"\b(?:https?://)?(?:www\.)?([a-z0-9][a-z0-9\-]{1,62}(?:\.[a-z0-9\-]{2,62})*\.(?:de|com|net|org|eu|info|at|ch))\b", re.I)
RE_EMAIL_DOMAIN = re.compile(r"@([a-z0-9][a-z0-9\-.]+\.[a-z]{2,})", re.I)
RE_IBAN = re.compile(r"\b([A-Z]{2}\d{2}(?:\s?[0-9]{4}){4,7}(?:\s?[0-9]{1,4})?)\b")
RE_USTID = re.compile(r"\b(DE\s?\d{9})\b")
RE_CREDITOR = re.compile(r"\b(DE\d{2}\s?ZZZ\s?\d{8,})\b", re.I)
GENERIC_DOMAINS = {"gmail.com", "web.de", "gmx.de", "gmx.net", "t-online.de", "outlook.com", "hotmail.com",
                   "yahoo.com", "yahoo.de", "icloud.com", "freenet.de", "posteo.de", "mail.de"}


@dataclass
class SenderRule:
    name: str
    category: str = ""
    aliases: list[str] = field(default_factory=list)
    identifiers: list[str] = field(default_factory=list)
    subjects: dict[str, dict] = field(default_factory=dict)  # Dokumenttyp -> {"template", "count"}
    pages: dict[str, list[int]] = field(default_factory=dict)  # Dokumenttyp -> letzte Seitenzahlen
    dates: dict[str, dict] = field(default_factory=dict)  # Dokumenttyp -> wo das Datum steht
    count: int = 0

    def typical_pages(self, doc_type: str) -> int | None:
        seen = self.pages.get(doc_type or ANY_TYPE) or []
        if len(seen) < PAGES_MIN:
            return None
        n = max(set(seen), key=seen.count)
        return n if seen.count(n) / len(seen) >= PAGES_SHARE else None


@dataclass
class Rules:
    senders: list[SenderRule] = field(default_factory=list)
    blocked_identifiers: list[str] = field(default_factory=list)

    # ---- Nachschlagen

    def find(self, name: str) -> SenderRule | None:
        n = _norm(name)
        if not n:
            return None
        for r in self.senders:
            if _norm(r.name) == n or any(_norm(a) == n for a in r.aliases):
                return r
        # Texterkennung verwechselt ähnliche Zeichen und verschluckt Leerzeichen ("Te1ekom")
        k = _ocr_key(name)
        if len(k) >= OCR_KEY_MIN:
            for r in self.senders:
                if any(_ocr_key(a) == k for a in (r.name, *r.aliases)):
                    return r
        return None

    def canonical(self, name: str) -> str:
        r = self.find(name)
        return r.name if r else name

    def names(self) -> list[tuple[str, str]]:
        """(Schreibweise, Absender) für die Suche im Text: Name und alle Aliase."""
        out = []
        for r in self.senders:
            out.append((r.name, r.name))
            out += [(a, r.name) for a in r.aliases]
        return out

    def by_identifier(self, identifiers: set[str]) -> list[tuple[SenderRule, str]]:
        return [(r, i) for r in self.senders for i in r.identifiers if i in identifiers]

    def subject_for(self, sender: str, doc_type: str, ctx: dict) -> str | None:
        r = self.find(sender)
        if not r:
            return None
        entry = r.subjects.get(doc_type or ANY_TYPE)
        if not entry or (not doc_type and entry.get("count", 0) < ANY_TYPE_MIN_COUNT):
            return None
        if is_name(entry["template"], [r.name, *r.aliases]):
            return None  # früher aus Versehen gelernt: der Absender ist kein Betreff
        return fill_template(entry["template"], ctx)

    def date_rule(self, sender: str, doc_type: str) -> dict | None:
        r = self.find(sender)
        return r.dates.get(doc_type or ANY_TYPE) if r else None

    # ---- Lernen

    def learn(self, final: dict, auto: dict, identifiers: set[str], renamed: bool = False) -> SenderRule | None:
        """final: abgelegte Felder; auto: Vorschläge der Erkennung (raw_sender, subject, doc_type, ctx).

        renamed: Der Nutzer hat den Absender selbst geändert, und der gelesene Name steht wirklich im
        Briefkopf. Dann ist es derselbe Absender unter anderem Namen, und die neueste Korrektur gilt.
        """
        name = (final.get("sender") or "").strip()
        if not name:
            return None
        rule = self.find(name)
        if rule is None:
            rule = SenderRule(name=name)
            self.senders.append(rule)
        elif _norm(rule.name) != _norm(name):
            # Ordnername wurde geändert: der neue Name gilt, der alte bleibt als Alias
            rule.aliases.append(rule.name)
            rule.name = name
        raw = (auto.get("raw_sender") or "").strip()
        if raw and _norm(raw) != _norm(rule.name) and not any(_norm(a) == _norm(raw) for a in rule.aliases):
            other = self.find(raw)
            if renamed and other is not None and other is not rule:
                other = self._take_over(rule, other, raw)
            if other is None or other is rule:
                rule.aliases.append(raw)
        if final.get("category"):
            rule.category = final["category"]
        self._learn_identifiers(rule, identifiers)
        # Nur einen selbst geänderten Betreff lernen: einen unveränderten liefert die Erkennung ohnehin,
        # und eine feste Vorlage würde Abweichungen überdecken (z. B. "Anmeldung" statt "Abmeldung").
        changed = (final.get("subject") or "").strip() != (auto.get("subject") or "").strip()
        template = make_template(final.get("subject", ""), auto.get("ctx") or {}) if changed else None
        if template and not is_name(template, [name, raw, rule.name, *rule.aliases]):
            key = auto.get("doc_type") or ANY_TYPE
            entry = rule.subjects.get(key)
            if entry and entry["template"] == template:
                entry["count"] += 1
            else:
                rule.subjects[key] = {"template": template, "count": 1}
        rule.count += 1
        return rule

    def _take_over(self, rule: SenderRule, other: SenderRule, raw: str) -> SenderRule | None:
        """Schreibweise 'raw' von einer anderen Regel übernehmen. Liefert den Besitzer, falls sie dort bleibt.

        Wurde der Absender vorher schon ein paar Mal unkorrigiert abgelegt, gibt es für den alten Namen
        eine eigene Regel. Sie geht in der neuen auf; eine gut eingeführte Regel bleibt bestehen.
        """
        if other.count < ESTABLISHED:
            self.senders.remove(other)
            taken = {_norm(a) for a in (rule.name, raw, *rule.aliases)}
            rule.aliases += [a for a in (other.name, *other.aliases) if _norm(a) not in taken]
            rule.identifiers += [i for i in other.identifiers if i not in rule.identifiers]
            for k, v in other.subjects.items():
                rule.subjects.setdefault(k, v)
            for k, v in other.dates.items():
                rule.dates.setdefault(k, v)
            for k, v in other.pages.items():
                rule.pages[k] = (v + rule.pages.get(k, []))[-PAGES_KEEP:]
            rule.count += other.count
            return None
        if _norm(other.name) == _norm(raw):
            return other
        other.aliases = [a for a in other.aliases if _norm(a) != _norm(raw)]
        return None

    def learn_pages(self, sender: str, doc_type: str, n: int) -> None:
        rule = self.find(sender)
        if rule is None or n < 1:
            return
        key = doc_type or ANY_TYPE
        rule.pages[key] = (rule.pages.get(key, []) + [int(n)])[-PAGES_KEEP:]

    def _learn_identifiers(self, rule: SenderRule, identifiers: set[str]) -> None:
        for ident in sorted(identifiers):
            if ident in self.blocked_identifiers or ident in rule.identifiers:
                continue
            owners = [r for r in self.senders if r is not rule and ident in r.identifiers]
            if owners:
                # gehört nicht eindeutig zu einem Absender (z. B. die eigene IBAN): sperren
                for o in owners:
                    o.identifiers.remove(ident)
                self.blocked_identifiers.append(ident)
            else:
                rule.identifiers.append(ident)


def learn_filed(learned: Rules, inp: dict) -> tuple[SenderRule | None, dict]:
    """Aus einer Ablage lernen. inp: final, auto, identifiers, renamed, pages (Anzahl), date_mark.

    Liefert die Regel des Absenders und die Änderung an den Regeln (für revert).
    """
    before, blocked = _snapshot(learned), list(learned.blocked_identifiers)
    auto = inp["auto"]
    rule = learned.learn(inp["final"], auto, set(inp["identifiers"]), renamed=inp["renamed"])
    if rule:
        learned.learn_pages(rule.name, auto.get("doc_type"), inp["pages"])
        if inp.get("date_mark"):
            rule.dates[auto.get("doc_type") or ANY_TYPE] = dict(inp["date_mark"])
    after = _snapshot(learned)
    return rule, {"before": [r for r in before if r not in after], "after": [r for r in after if r not in before],
                  "blocked": [i for i in learned.blocked_identifiers if i not in blocked]}


def revert(learned: Rules, change: dict) -> bool:
    """Änderung aus learn_filed zurücknehmen. False, wenn die Regeln nicht mehr so sind wie direkt danach."""
    now = _snapshot(learned)
    if any(r not in now for r in change["after"]) or any(r in now for r in change["before"]):
        return False
    gone = [i for i, r in enumerate(now) if r in change["after"]]
    keep = [r for i, r in enumerate(learned.senders) if i not in gone]
    at = gone[0] if gone else len(keep)
    keep[at:at] = [_sender_rule(r) for r in change["before"]]
    learned.senders = keep
    learned.blocked_identifiers = [i for i in learned.blocked_identifiers if i not in change["blocked"]]
    return True


def _snapshot(learned: Rules) -> list[dict]:
    """Regeln als eigenständige, vergleichbare Kopie (gleich vor und nach dem Speichern)."""
    return [asdict(_sender_rule(asdict(r))) for r in learned.senders]


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9äöüß]+", " ", (s or "").lower()).strip()


def _ocr_key(s: str) -> str:
    """Name ohne Leer-/Satzzeichen, leicht verwechselbare Zeichen vereinheitlicht."""
    k = re.sub(r"[^a-z0-9äöüß|]+", "", (s or "").lower())
    k = k.translate(str.maketrans("1i|05äöü", "lllosaou"))
    return k.replace("rn", "m").replace("vv", "w")


# Wörter, die einen Absendernamen nicht zum Betreff machen ("Ihre Telekom GmbH", "Schreiben der Telekom")
NO_TOPIC = set("""gmbh mbh ag kg co ohg gbr ug se eg e v ev kgaa kdör inc ltd haftungsbeschränkt www de com
    der die das des den dem für und von vom zu zur zum im in am an auf mit bei
    ihr ihre ihrer ihren firma absender schreiben brief""".split())


def is_name(subject: str, names: list[str]) -> bool:
    """Ist der Betreff genau einer der Namen (bis auf Satzzeichen und Lesefehler)?"""
    key = _ocr_key(subject)
    return bool(key) and any(_ocr_key(n) == key for n in names)


def only_sender(subject: str, names: list[str]) -> bool:
    """Nennt der Betreff nur den Absender, ganz oder in Teilen, und kein Thema?

    "Telekom" oder "Telekom 2025" bei "Telekom Deutschland GmbH": ja; "Telekom Mobilfunkrechnung": nein.
    """
    if is_name(subject, names):
        return True
    words = [w for w in _norm(subject).split() if w not in NO_TOPIC and not w.isdigit()]
    if not words:
        return False
    keys = [_ocr_key(w) for w in words]
    for name in names:
        all_words = _norm(name).split()
        parts = [w for w in all_words if w not in NO_TOPIC]
        name_keys = [_ocr_key(w) for w in parts]
        if name_keys and "".join(keys) == "".join(name_keys):
            return True
        # Abkürzung: "KIT" für "Karlsruher Institut für Technologie", "LfF" für "Landesamt für Finanzen"
        abbreviations = ["".join(w[0] for w in ws) for ws in (all_words, parts)]
        name_keys += [_ocr_key(a) for a in abbreviations if len(a) >= 3]
        if all(_like_any(k, name_keys) for k in keys):
            return True
    return False


def _like_any(key: str, others: list[str]) -> bool:
    return any(key == o or (min(len(key), len(o)) >= OCR_KEY_MIN and SequenceMatcher(None, key, o).ratio() >= 0.85)
               for o in others)


def extract_identifiers(text: str) -> set[str]:
    """Eindeutige Merkmale eines Absenders (aus Briefkopf und Fußzeile)."""
    out: set[str] = set()
    for rx in (RE_DOMAIN, RE_EMAIL_DOMAIN):
        for m in rx.finditer(text):
            d = m.group(1).lower().strip(".")
            d = re.sub(r"^www\.", "", d)
            if d not in GENERIC_DOMAINS and "." in d:
                out.add(d)
    for m in RE_IBAN.finditer(text):
        iban = m.group(1).replace(" ", "")
        if 15 <= len(iban) <= 34:
            out.add(iban)
    for rx in (RE_USTID, RE_CREDITOR):
        for m in rx.finditer(text):
            out.add(m.group(1).replace(" ", "").upper())
    return out


def make_template(subject: str, ctx: dict) -> str | None:
    """'Gehaltsabrechnung 2020-04' + {zeitraum: '2020-04'} -> 'Gehaltsabrechnung {zeitraum}'."""
    s = (subject or "").strip()
    if not s:
        return None
    for key in ("zeitraum", "jahr"):  # längere Werte zuerst ersetzen
        value = ctx.get(key)
        if value and value in s:
            s = s.replace(value, "{" + key + "}")
    return s


def fill_template(template: str, ctx: dict) -> str | None:
    out = template
    for key in re.findall(r"\{(\w+)\}", template):
        if not ctx.get(key):
            return None  # Wert fehlt in diesem Dokument: Vorlage passt nicht
        out = out.replace("{" + key + "}", str(ctx[key]))
    return out


# --------------------------------------------------------------------------- Laden/Speichern

_lock = threading.RLock()
_cache: Rules | None = None


def path():
    return config.data_dir() / "rules.yaml"


def load() -> Rules:
    global _cache
    with _lock:
        if _cache is None:
            _cache = parse(path().read_text(encoding="utf-8")) if path().exists() else Rules()
        return _cache


def parse(text: str) -> Rules:
    raw = yaml.safe_load(text) or {}
    if not isinstance(raw, dict):
        raise ValueError("Regeldatei hat kein gültiges Format")
    senders = []
    for s in raw.get("senders") or []:
        if not isinstance(s, dict) or not str(s.get("name", "")).strip():
            continue
        senders.append(_sender_rule(s))
    return Rules(senders=senders, blocked_identifiers=[str(b) for b in raw.get("blocked_identifiers") or []])


def _sender_rule(s: dict) -> SenderRule:
    subjects = {}
    for k, v in (s.get("subjects") or {}).items():
        if isinstance(v, str):
            v = {"template": v, "count": 1}
        if isinstance(v, dict) and v.get("template"):
            subjects[str(k)] = {"template": str(v["template"]), "count": int(v.get("count", 1))}
    return SenderRule(
        name=str(s["name"]).strip(), category=str(s.get("category") or ""),
        aliases=[str(a) for a in s.get("aliases") or []],
        identifiers=[str(i) for i in s.get("identifiers") or []],
        subjects=subjects, pages=clean_pages(s.get("pages")),
        dates=clean_dates(s.get("dates")), count=int(s.get("count") or 0),
    )


def clean_pages(raw) -> dict[str, list[int]]:
    out: dict[str, list[int]] = {}
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        if isinstance(v, list):
            nums = [int(x) for x in v if isinstance(x, (int, str)) and str(x).isdigit() and int(x) > 0]
            if nums:
                out[str(k)] = nums[-PAGES_KEEP:]
    return out


def clean_dates(raw) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        try:
            out[str(k)] = {"label": str(v.get("label") or ""), "where": str(v.get("where") or ""),
                           "precision": v["precision"] if v.get("precision") in ("monat", "jahr") else "tag",
                           "x": float(v["x"]), "y": float(v["y"]), "page": int(v.get("page") or 0)}
        except (AttributeError, KeyError, TypeError, ValueError):
            continue  # von Hand verändert und unbrauchbar
    return out


def dump(rules: Rules) -> str:
    header = ("# Gelernte Regeln von Bob der Scanmeister.\n"
              "# Wird beim Ablegen automatisch ergänzt; Änderungen von Hand sind erlaubt.\n")
    return header + yaml.safe_dump(asdict(rules), allow_unicode=True, sort_keys=False)


def save(rules: Rules) -> None:
    global _cache
    with _lock:
        tmp = path().with_suffix(".tmp")
        tmp.write_text(dump(rules), encoding="utf-8")
        os.replace(tmp, path())
        _cache = rules


def merge(base: Rules, other: Rules) -> Rules:
    """Import: Regeln eines anderen PCs dazunehmen; bei gleichem Absender wird zusammengeführt."""
    for o in other.senders:
        r = base.find(o.name)
        if r is None:
            base.senders.append(o)
            continue
        r.category = o.category or r.category
        r.aliases += [a for a in o.aliases if a not in r.aliases and _norm(a) != _norm(r.name)]
        r.identifiers += [i for i in o.identifiers if i not in r.identifiers]
        for k, v in o.subjects.items():
            r.subjects.setdefault(k, v)
        for k, v in o.dates.items():
            r.dates.setdefault(k, v)
        for k, v in o.pages.items():
            r.pages[k] = (r.pages.get(k, []) + v)[-PAGES_KEEP:]
        r.count += o.count
    base.blocked_identifiers += [b for b in other.blocked_identifiers if b not in base.blocked_identifiers]
    for r in base.senders:
        r.identifiers = [i for i in r.identifiers if i not in base.blocked_identifiers]
    return base


def reset_cache() -> None:
    global _cache
    with _lock:
        _cache = None
