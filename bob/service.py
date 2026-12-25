"""Ablauflogik für Stapel: analysieren, Dokumente aus dem Layout bilden, ablegen, verwerfen."""
from __future__ import annotations

import copy
import hashlib
import os
import logging
import shutil
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import pymupdf

from bob import archive, archive_index, config, db, examples, llm, rules
from bob.analysis import ai
from bob.analysis import fields as fieldrules
from bob.analysis import recognize, split
from bob.analysis.pages import PageInfo, analyze_document

log = logging.getLogger("bob")

PDF_EXT = {".pdf"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp"}
SUPPORTED_EXT = PDF_EXT | IMAGE_EXT


# Schützt Lesen-Ändern-Schreiben eines Stapels: Oberfläche und KI-Hintergrund ändern gleichzeitig
_mutex = threading.RLock()
FIELDS = ("sender", "category", "subject")


class ConflictError(Exception):
    pass


def ki_active() -> bool:
    return config.load().llm_enabled and llm.available()


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def work_dir() -> Path:
    d = config.data_dir() / "work"
    d.mkdir(exist_ok=True)
    return d


def cache_dir(batch_id: int) -> Path:
    d = config.data_dir() / "cache" / str(batch_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


# --------------------------------------------------------------------------- Aufnahme

def register(source: Path) -> int:
    """Neue Scan-Datei aufnehmen. Bilder werden in ein PDF umgewandelt (Original bleibt unberührt)."""
    sha = sha256_of(source)
    scan_date = datetime.fromtimestamp(source.stat().st_mtime).date().isoformat()
    batch_id = db.create_batch(source, source, sha, scan_date)
    if source.suffix.lower() in IMAGE_EXT:
        db.update(batch_id, work_path=str(_image_to_pdf(batch_id, source)))
    log.info("Neuer Stapel %s: %s", batch_id, source.name)
    return batch_id


def _image_to_pdf(batch_id: int, source: Path) -> Path:
    work = work_dir() / f"{batch_id}.pdf"
    with pymupdf.open(source) as img:
        pdf_bytes = img.convert_to_pdf()
    with pymupdf.open("pdf", pdf_bytes) as pdf:
        pdf.save(work)
    return work


def analyze(batch_id: int) -> None:
    b = db.get(batch_id)
    if not b:
        return
    s = config.load()
    db.update(batch_id, status=db.ANALYSE, error=None)
    try:
        ocr_copy = None
        with pymupdf.open(b["work_path"]) as doc:
            pages = analyze_document(doc, s.blank_ink_ratio, s.blank_margin)
            if any(p.ocr_done for p in pages):
                # neue Textebene als Arbeitskopie sichern; das Original bleibt unberührt
                ocr_copy = work_dir() / f"{batch_id}.pdf"
                doc.save(ocr_copy.with_suffix(".tmp"), garbage=3, deflate=True)
        if ocr_copy:
            os.replace(ocr_copy.with_suffix(".tmp"), ocr_copy)
            db.update(batch_id, work_path=str(ocr_copy))
        layout = split.propose(pages)
        _length_hints(pages, layout)
        if ki_active():
            for entry in layout:
                if entry["unsure"] and entry["score"] is not None:
                    entry["ki"] = "wartet"
        docs = build_docs(pages, layout, {}, b["scan_date"])
        db.update(batch_id, status=db.BEREIT, page_count=len(pages), pages=[p.to_dict() for p in pages],
                  layout=layout, docs=docs, ki_pending=_ki_count(layout, docs))
        shutil.rmtree(cache_dir(batch_id), ignore_errors=True)
        log.info("Stapel %s analysiert: %s Seiten, %s Dokumente", batch_id, len(pages), len(docs))
    except Exception as e:  # noqa: BLE001 – Fehler wird im Stapel angezeigt
        log.exception("Analyse von Stapel %s fehlgeschlagen", batch_id)
        db.update(batch_id, status=db.FEHLER, error=f"Analyse fehlgeschlagen: {e}")


def _drop_work_copy(b: dict, values: dict[str, Any]) -> None:
    """Nach Abschluss: Arbeitskopie löschen, die Vorschau zeigt dann das weggeräumte Original."""
    work = Path(b["work_path"])
    if work.parent == work_dir() and work.exists():
        try:
            work.unlink()
        except OSError:
            return  # z. B. noch geöffnet; bleibt liegen, schadet nicht
        values["work_path"] = values.get("source_path", b["source_path"])


# --------------------------------------------------------------------------- Dokumente

def auto_fields(pages: list[PageInfo], scan_date: str) -> dict[str, Any]:
    """Vorschläge der Regeln für ein Dokument; was unsicher bleibt, merkt sich die KI vor."""
    s = config.load()
    d, score = fieldrules.document_date(pages)
    if d is None or score < 1:
        values: dict[str, Any] = {"date": scan_date, "date_source": "scan"}
    else:
        values = {"date": d.isoformat(), "date_source": "dokument"}
    r = recognize.recognize(pages, s.categories, archive.known_senders(s.archive_dir), rules.load(),
                            doc_year=d.year if d else None)
    unsure = [f for f in FIELDS if f in r.unsure or not getattr(r, f)]
    values.update(sender=r.sender, category=r.category, subject=r.subject, doc_type=r.doc_type,
                  hints=r.hints, unsure=unsure, edited=[],
                  ki="wartet" if unsure and ki_active() else None,
                  auto={"raw_sender": r.raw_sender, "subject": r.subject, "doc_type": r.doc_type, "ctx": r.ctx},
                  duplicates=archive_index.find_duplicates("\n".join(p.text for p in pages)))
    return values


def _length_hints(pages: list[PageInfo], layout: list[dict]) -> list[int]:
    """Gelernte Seitenzahlen (je Absender und Dokumenttyp) auf unsichere Trennstellen anwenden."""
    learned = rules.load()
    if not any(r.pages for r in learned.senders):
        return []
    s = config.load()
    known = archive.known_senders(s.archive_dir)
    cache: dict[int, tuple[int, str] | None] = {}

    def typical(group: list[int]):
        first = group[0]
        if first not in cache:
            r = recognize.recognize([pages[first]], s.categories, known, learned)
            rule = learned.find(r.sender) if r.sender and "sender" not in r.unsure else None
            n = rule.typical_pages(r.doc_type) if rule else None
            what = r.doc_type or "Dokumente"
            cache[first] = (n, f"{rule.name}: {what} meist {n} Seite{'' if n == 1 else 'n'}") if n else None
        return cache[first]

    return split.apply_length_hints(layout, typical)


def _session_rules(batches: list[dict]) -> rules.Rules:
    """Gelernte Regeln plus Korrekturen an noch nicht abgelegten Dokumenten.

    Diese Korrekturen gelten nur vorläufig: gespeichert wird eine Regel erst beim Ablegen. Bis dahin
    werden sie jedes Mal neu berechnet, eine zurückgenommene Korrektur hinterlässt also nichts.
    """
    learned = rules.load()
    corrected = [(b, d) for b in batches if b["status"] == db.BEREIT for d in b["docs"].values()
                 if not d.get("filed") and set(FIELDS) & set(d.get("edited", []))]
    if not corrected:
        return learned
    session = copy.deepcopy(learned)
    for b, d in sorted(corrected, key=lambda x: x[1].get("edited_at", "")):  # die letzte Korrektur gilt
        edited = d["edited"]
        if "sender" in d.get("unsure", []):
            continue  # Absender noch fraglich: nichts daraus ableiten
        auto = d.get("auto") or {}
        # Nur selbst Geändertes übernehmen, der Rest ist noch nicht bestätigt
        final = {"sender": d.get("sender", ""),
                 "category": d.get("category", "") if "category" in edited else "",
                 "subject": d.get("subject", "") if "subject" in edited else auto.get("subject", "")}
        first = PageInfo.from_dict(b["pages"][d["pages"][0]])
        session.learn(final, auto, rules.extract_identifiers(recognize.letterhead_and_footer_text(first)))
    return session


def _undo_learned(d: dict) -> None:
    """Früher nachgezogene Felder auf den ursprünglichen Vorschlag zurücksetzen."""
    for f, old in d.pop("before", {}).items():
        d[f] = old["value"]
        hints = d.setdefault("hints", {})
        if old["hint"] is None:
            hints.pop(f, None)
        else:
            hints[f] = old["hint"]
        if old["unsure"] and f not in d.setdefault("unsure", []):
            d["unsure"] = sorted([*d["unsure"], f], key=FIELDS.index)
        if old["ki"] == "wartet" and d.get("ki") is None and ki_active():
            d["ki"] = "wartet"


def resuggest(exclude: tuple[int, str] | None = None, hints: bool = False) -> int:
    """Nach dem Lernen oder einer Korrektur: offene Dokumente mit den neuen Regeln neu vorschlagen.

    Geändert wird nur, was der Nutzer nicht selbst bearbeitet hat und was die Regeln jetzt sicher wissen.
    hints: auch gelernte Seitenzahlen auf unsichere Trennstellen anwenden (nur in Stapeln, aus denen
    noch nichts abgelegt ist). Liefert die Anzahl geänderter Stapel.
    """
    s = config.load()
    known = archive.known_senders(s.archive_dir)
    changed = 0
    with _mutex:
        batches = db.list_batches(include_done=False)
        learned = _session_rules(batches)
        for b in batches:
            if b["status"] != db.BEREIT:
                continue
            pages = [PageInfo.from_dict(p) for p in b["pages"]]
            dirty = layout_changed = False
            if hints and not any(d.get("filed") for d in b["docs"].values()) and _length_hints(pages, b["layout"]):
                for e in b["layout"]:
                    if e.get("hint") and e.get("ki") == "wartet" and not e["unsure"]:
                        e["ki"] = None  # jetzt sicher: KI nicht mehr nötig
                b["docs"] = build_docs(pages, b["layout"], b["docs"], b["scan_date"])
                dirty = layout_changed = True
            for key, d in b["docs"].items():
                if d.get("filed") or (exclude and exclude == (b["id"], key)):
                    continue
                try:
                    year = datetime.fromisoformat(d["date"]).year if d.get("date") else None
                except ValueError:
                    year = None
                r = recognize.recognize([pages[i] for i in d["pages"]], s.categories, known, learned, doc_year=year)
                snapshot = copy.deepcopy(d)
                _undo_learned(d)
                for f in FIELDS:
                    new = getattr(r, f)
                    if f in d.get("edited", []) or not new or f in r.unsure or new == d.get(f):
                        continue
                    d.setdefault("before", {})[f] = {
                        "value": d.get(f, ""), "hint": d.get("hints", {}).get(f),
                        "unsure": f in d.get("unsure", []), "ki": d.get("ki")}
                    d[f] = new
                    d.setdefault("hints", {})[f] = r.hints.get(f, "gelernt")
                    if f in d.get("unsure", []):
                        d["unsure"].remove(f)
                if d.get("before") and d.get("ki") == "wartet" and not d.get("unsure"):
                    d["ki"] = None  # nichts mehr offen: KI nicht mehr nötig
                dirty = dirty or d != snapshot
            if dirty:
                changed += 1
                extra = {"layout": b["layout"]} if layout_changed else {}
                db.update(b["id"], docs=b["docs"], ki_pending=_ki_count(b["layout"], b["docs"]), **extra)
    return changed


def _ki_count(layout: list[dict], docs: dict[str, dict]) -> int:
    return (sum(1 for l in layout if l.get("ki") == "wartet")
            + sum(1 for d in docs.values() if d.get("ki") == "wartet" and not d.get("filed")))


def build_docs(pages: list[PageInfo], layout: list[dict], old: dict[str, dict], scan_date: str) -> dict[str, dict]:
    """Dokumente aus dem Layout bilden. Felder bleiben erhalten, solange die erste Seite gleich bleibt."""
    docs: dict[str, dict] = {}
    for group in split.groups(layout):
        key = str(group[0])
        prev = old.get(key)
        if prev is not None:
            entry = dict(prev)
            if not entry.get("filed"):
                entry["pages"] = group
        else:
            entry = {"pages": group, "filed": None, **auto_fields([pages[i] for i in group], scan_date)}
        docs[key] = entry
    return docs


def set_layout(batch_id: int, new_layout: list[dict]) -> dict:
    with _mutex:
        return _set_layout(batch_id, new_layout)


def _set_layout(batch_id: int, new_layout: list[dict]) -> dict:
    b = _ready_batch(batch_id)
    old_layout = b["layout"]
    if len(new_layout) != len(old_layout):
        raise ConflictError("Seitenanzahl passt nicht")
    layout = []
    for old, new in zip(old_layout, new_layout):
        entry = dict(old)
        entry["blank"] = bool(new.get("blank", old["blank"]))
        entry["rotate"] = int(new.get("rotate", old["rotate"])) % 360
        entry["split_before"] = bool(new.get("split_before", old["split_before"]))
        if entry["split_before"] != old["split_before"] or entry["blank"] != old["blank"]:
            entry["user"] = True          # vom Nutzer entschieden: KI fasst die Stelle nicht mehr an
            if entry.get("ki") == "wartet":
                entry["ki"] = None
        layout.append(entry)
    pages = [PageInfo.from_dict(p) for p in b["pages"]]
    # Bereits abgelegte Dokumente dürfen sich nicht mehr verändern: ihre Seiten müssen in der
    # neuen Aufteilung genau eine Gruppe bilden, mit unveränderter Drehung.
    new_groups = split.groups(layout)
    for d in b["docs"].values():
        if d.get("filed") and (d["pages"] not in new_groups or any(
            layout[i]["rotate"] != old_layout[i]["rotate"] for i in d["pages"]
        )):
            raise ConflictError("Bereits abgelegte Dokumente können nicht mehr verändert werden")
    docs = build_docs(pages, layout, b["docs"], b["scan_date"])
    db.update(batch_id, layout=layout, docs=docs, ki_pending=_ki_count(layout, docs))
    return db.get(batch_id)


def set_fields(batch_id: int, key: str, values: dict, apply_to_open: bool = False) -> dict:
    """Felder eines Dokuments ändern.

    apply_to_open: Eingabe ist fertig, die Korrektur gleich auf alle offenen Dokumente anwenden
    (das bearbeitete Dokument selbst bleibt, wie es der Nutzer sieht).
    """
    with _mutex:
        b = _ready_batch(batch_id)
        doc = b["docs"].get(key)
        if doc is None:
            raise ConflictError("Dokument nicht gefunden")
        if doc.get("filed"):
            raise ConflictError("Dokument ist bereits abgelegt")
        edited = doc.setdefault("edited", [])
        for k in ("date", "subject", "category", "sender"):
            if k in values:
                v = str(values[k] or "").strip()
                if v == doc.get(k, ""):
                    continue
                doc[k] = v
                if k not in edited:
                    edited.append(k)
                if k in doc.get("unsure", []):
                    doc["unsure"].remove(k)
                doc.setdefault("hints", {})[k] = "von dir"
                doc.get("before", {}).pop(k, None)
                if k in FIELDS:
                    doc["edited_at"] = datetime.now().isoformat()
                if k == "date":
                    doc["date_source"] = "nutzer"
        db.update(batch_id, docs=b["docs"])
        if apply_to_open:
            try:
                resuggest(exclude=(batch_id, key))
            except Exception:  # noqa: BLE001 – die Eingabe selbst ist schon gespeichert
                log.exception("Korrektur auf offene Dokumente anwenden fehlgeschlagen")
        return db.get(batch_id)


def file_doc(batch_id: int, key: str) -> dict:
    with _mutex:
        return _file_doc(batch_id, key)


def _file_doc(batch_id: int, key: str) -> dict:
    b = _ready_batch(batch_id)
    doc = b["docs"].get(key)
    if doc is None:
        raise ConflictError("Dokument nicht gefunden")
    if doc.get("filed"):
        return b
    s = config.load()
    rotations = {i: b["layout"][i]["rotate"] for i in doc["pages"]}
    target = archive.file_document(b["work_path"], doc["pages"], rotations, doc, s.archive_dir)
    doc["filed"] = str(target)
    doc["filed_at"] = datetime.now().isoformat(timespec="seconds")
    doc["ki"] = None
    db.update(batch_id, docs=b["docs"], ki_pending=_ki_count(b["layout"], b["docs"]))
    log.info("Abgelegt: %s", target)
    _learn_from(b, doc, target)
    _finish_if_done(batch_id)
    return db.get(batch_id)


def _learn_from(b: dict, doc: dict, target: Path) -> None:
    """Aus dem abgelegten Dokument lernen; Fehler hier dürfen die Ablage nie verhindern."""
    try:
        pages = [PageInfo.from_dict(b["pages"][i]) for i in doc["pages"]]
        learned = rules.load()
        auto = doc.get("auto") or {}
        ids = rules.extract_identifiers(recognize.letterhead_and_footer_text(pages[0]))
        old = learned.find(doc.get("sender", ""))
        before = old.typical_pages(auto.get("doc_type")) if old else None
        rule = learned.learn(doc, auto, ids)
        after = None
        if rule:
            learned.learn_pages(rule.name, auto.get("doc_type"), len(doc["pages"]))
            after = rule.typical_pages(auto.get("doc_type"))
        rules.save(learned)
        archive_index.add(target, "\n".join(p.text for p in pages))
        examples.add(pages[0].text, doc.get("sender", ""), doc.get("category", ""), doc.get("subject", ""))
        resuggest(hints=after is not None and after != before)
    except Exception:  # noqa: BLE001
        log.exception("Lernen aus %s fehlgeschlagen", target)


def file_all(batch_id: int) -> tuple[dict, dict[str, str]]:
    with _mutex:
        return _file_all(batch_id)


def _file_all(batch_id: int) -> tuple[dict, dict[str, str]]:
    b = _ready_batch(batch_id)
    errors: dict[str, str] = {}
    for key, doc in b["docs"].items():
        if doc.get("filed"):
            continue
        try:
            _file_doc(batch_id, key)
        except (archive.FilingError, ConflictError, OSError) as e:
            errors[key] = str(e)
    return db.get(batch_id), errors


def _finish_if_done(batch_id: int) -> None:
    b = db.get(batch_id)
    if not b["docs"] or not all(d.get("filed") for d in b["docs"].values()):
        return
    s = config.load()
    source = Path(b["source_path"])
    values: dict[str, Any] = {"status": db.ABGELEGT, "ki_pending": 0}
    if source.exists() and s.inbox_dir:
        moved = archive.move_original(source, s.inbox_dir)
        values["source_path"] = str(moved)
        if b["work_path"] == b["source_path"]:
            values["work_path"] = str(moved)
    _drop_work_copy(b, values)
    db.update(batch_id, **values)


def discard(batch_id: int) -> dict:
    with _mutex:
        return _discard(batch_id)


def _discard(batch_id: int) -> dict:
    b = db.get(batch_id)
    if not b:
        raise ConflictError("Stapel nicht gefunden")
    if any(d.get("filed") for d in (b["docs"] or {}).values()):
        raise ConflictError("Aus diesem Stapel wurden schon Dokumente abgelegt")
    s = config.load()
    values: dict[str, Any] = {"status": db.VERWORFEN, "ki_pending": 0}
    source = Path(b["source_path"])
    if source.exists() and s.inbox_dir:
        moved = archive.move_original(source, s.inbox_dir, archive.DISCARDED_DIR)
        values["source_path"] = str(moved)
        if b["work_path"] == b["source_path"]:
            values["work_path"] = str(moved)
    # Arbeitskopie (OCR-Textebene) bleibt liegen, damit der Stapel unverändert zurückgeholt werden kann
    db.update(batch_id, **values)
    log.info("Stapel %s verworfen", batch_id)
    return db.get(batch_id)


def restore(batch_id: int) -> dict:
    with _mutex:
        return _restore(batch_id)


def _restore(batch_id: int) -> dict:
    """Verworfenen Stapel zurückholen: Original zurück in den Eingang, Prüfung geht weiter, wo sie war."""
    b = db.get(batch_id)
    if not b:
        raise ConflictError("Stapel nicht gefunden")
    if b["status"] != db.VERWORFEN:
        raise ConflictError("Stapel ist nicht verworfen")
    source = Path(b["source_path"])
    if not source.exists():
        raise ConflictError(f"Die Scan-Datei ist nicht mehr vorhanden: {source}")
    s = config.load()
    values: dict[str, Any] = {}
    if s.inbox_dir and Path(s.inbox_dir).is_dir() and source.parent.resolve() != Path(s.inbox_dir).resolve():
        moved = archive.move_back(source, s.inbox_dir)
        values["source_path"] = str(moved)
        if b["work_path"] == b["source_path"]:
            values["work_path"] = str(moved)
        source = moved
    work = Path(values.get("work_path", b["work_path"]))
    own_copy = work.parent == work_dir() and work.exists()
    if not own_copy and source.suffix.lower() in IMAGE_EXT:
        values["work_path"] = str(_image_to_pdf(batch_id, source))
    # Früher verworfene Stapel haben ihre OCR-Arbeitskopie verloren: dann neu analysieren
    ocr_lost = not own_copy and any(p.get("ocr_done") for p in b["pages"] or [])
    if not b["layout"] or not b["docs"] or ocr_lost:
        values.update(status=db.NEU, ki_pending=0)
    else:
        values.update(status=db.BEREIT, ki_pending=_ki_count(b["layout"], b["docs"]))
    db.update(batch_id, **values)
    log.info("Stapel %s zurückgeholt (%s)", batch_id, "neu analysieren" if values["status"] == db.NEU else "zu prüfen")
    return db.get(batch_id)


def reanalyze(batch_id: int) -> None:
    b = db.get(batch_id)
    if not b:
        raise ConflictError("Stapel nicht gefunden")
    if any(d.get("filed") for d in (b["docs"] or {}).values()):
        raise ConflictError("Aus diesem Stapel wurden schon Dokumente abgelegt")
    db.update(batch_id, status=db.NEU, ki_pending=0)


# --------------------------------------------------------------------------- Lokale KI

def ki_step(batch_id: int) -> None:
    """Eine offene KI-Aufgabe des Stapels erledigen: erst unsichere Trennstellen, dann Felder.

    Die KI rechnet ohne Sperre (dauert Sekunden); das Ergebnis wird danach unter Sperre nur
    übernommen, wenn der Nutzer an der Stelle inzwischen nichts geändert hat.
    """
    b = db.get(batch_id)
    if not b or b["status"] != db.BEREIT:
        return
    pages = [PageInfo.from_dict(p) for p in b["pages"]]
    layout, docs = b["layout"], b["docs"]

    idx = next((i for i, l in enumerate(layout) if l.get("ki") == "wartet"), None)
    if idx is not None:
        prev = next((j for j in range(idx - 1, -1, -1) if not layout[j]["blank"]), None)
        try:
            same = ai.same_document(llm.llm, pages[prev].text, pages[idx].text) if prev is not None else False
            verdict = "nein" if same else "ja"
        except llm.LLMError as e:
            log.warning("KI-Trennstelle fehlgeschlagen: %s", e)
            verdict = "fehler"
        with _mutex:
            b = db.get(batch_id)
            if not b or b["status"] != db.BEREIT:
                return
            entry = b["layout"][idx]
            touches_filed = any(d.get("filed") and (idx in d["pages"] or idx - 1 in d["pages"])
                                for d in b["docs"].values())
            if entry.get("ki") == "wartet" and not entry.get("user") and not touches_filed:
                entry["ki"] = verdict
                if verdict != "fehler":
                    delta = -2.5 if verdict == "nein" else 2.5
                    entry["score"] = (entry["score"] or 0) + delta
                    entry["split_before"] = entry["score"] > 0
                    entry["reasons"] = entry.get("reasons", []) + [
                        f"{'+' if delta > 0 else '−'}2.5 KI: {'neues Dokument' if delta > 0 else 'gehört zur Vorseite'}"]
            elif entry.get("ki") == "wartet":
                entry["ki"] = None
            docs = build_docs(pages, b["layout"], b["docs"], b["scan_date"])
            db.update(batch_id, layout=b["layout"], docs=docs, ki_pending=_ki_count(b["layout"], docs))
        return

    key = next((k for k, d in docs.items() if d.get("ki") == "wartet" and not d.get("filed")), None)
    if key is None:
        db.update(batch_id, ki_pending=0)
        return
    doc = docs[key]
    s = config.load()
    known = archive.known_senders(s.archive_dir)
    known_names = sorted({n for names in known.values() for n in names})
    text = "\n".join(pages[i].text for i in doc["pages"][:2])
    try:
        shots = examples.similar(text)
        res = ai.suggest_fields(llm.llm, text, s.categories, known_names, {f: doc.get(f, "") for f in FIELDS},
                                examples=shots)
        state = "fertig"
    except llm.LLMError as e:
        log.warning("KI-Felder fehlgeschlagen: %s", e)
        res, state = {}, "fehler"
    with _mutex:
        b = db.get(batch_id)
        if not b or b["status"] != db.BEREIT:
            return
        d = b["docs"].get(key)
        if d is None or d.get("filed") or d.get("ki") != "wartet" or d["pages"] != doc["pages"]:
            # inzwischen abgelegt oder umgebaut: ein umgebautes Dokument kommt beim nächsten Schritt erneut dran
            db.update(batch_id, ki_pending=_ki_count(b["layout"], b["docs"]))
            return
        for f in FIELDS:
            new = res.get(f, "")
            if not new or f in d.get("edited", []) or f not in d.get("unsure", []):
                continue
            if new == d.get(f):
                d["unsure"].remove(f)           # Regel und KI sind sich einig
                d["hints"][f] = d["hints"].get(f, "Regel") + " + KI"
            else:
                d[f] = new
                d.setdefault("hints", {})[f] = "KI"
        d["ki"] = state
        db.update(batch_id, docs=b["docs"], ki_pending=_ki_count(b["layout"], b["docs"]))


def _ready_batch(batch_id: int) -> dict:
    b = db.get(batch_id)
    if not b:
        raise ConflictError("Stapel nicht gefunden")
    if b["status"] != db.BEREIT:
        raise ConflictError(f"Stapel ist im Status '{b['status']}'")
    return b


# --------------------------------------------------------------------------- Darstellung

def render_page(batch_id: int, index: int, width: int) -> Path:
    width = max(80, min(int(width), 1600))
    out = cache_dir(batch_id) / f"{index}_{width}.png"
    if out.exists():
        return out
    b = db.get(batch_id)
    with pymupdf.open(b["work_path"]) as doc:
        page = doc[index]
        zoom = width / page.rect.width
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY, alpha=False)
        tmp = out.with_suffix(".tmp")
        pix.save(tmp, output="png")
        tmp.replace(out)
    return out


def batch_view(b: dict) -> dict:
    """Stapel für die Oberfläche aufbereiten."""
    s = config.load()
    docs = []
    for key, d in (b.get("docs") or {}).items():
        errors = archive.validate(d)
        docs.append({
            "key": key, **d,
            "errors": errors,
            "target": d.get("filed") or archive.preview_path(s.archive_dir, d),
        })
    duplicates = [{"id": o["id"], "filename": o["filename"], "status": o["status"]}
                  for o in db.find_by_sha(b["sha256"], b["id"])]
    pages = [
        {k: p[k] for k in ("index", "width", "height", "blank", "stamp", "pagenum", "has_text", "ocr_done", "ink")}
        for p in (b.get("pages") or [])
    ]
    return {
        "id": b["id"], "filename": b["filename"], "status": b["status"], "error": b["error"],
        "page_count": b["page_count"], "scan_date": b["scan_date"], "created_at": b["created_at"],
        "source_path": b["source_path"], "pages": pages, "layout": b.get("layout") or [],
        "docs": docs, "duplicates": duplicates, "ki_pending": b.get("ki_pending", 0),
    }


def batch_summary(b: dict) -> dict:
    docs = (b.get("docs") or {}).values()
    return {
        "id": b["id"], "filename": b["filename"], "status": b["status"], "error": b["error"],
        "page_count": b["page_count"], "created_at": b["created_at"], "updated_at": b["updated_at"],
        "doc_count": len(docs), "filed_count": sum(1 for d in docs if d.get("filed")),
        "ki_pending": b.get("ki_pending", 0),
    }
