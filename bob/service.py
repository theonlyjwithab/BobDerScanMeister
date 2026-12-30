"""Ablauflogik für Stapel: analysieren, Dokumente aus dem Layout bilden, ablegen, verwerfen."""
from __future__ import annotations

import hashlib
import os
import logging
import shutil
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

import pymupdf

from bob import archive, archive_index, config, db, examples, learnlog, llm, rules
from bob.analysis import ai
from bob.analysis import fields as fieldrules
from bob.analysis import marks, ocr, recognize, similar, split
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


class MarkError(Exception):
    """An der markierten Stelle ist kein eindeutiges Datum zu lesen."""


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
    with _open_source(source) as pdf:
        pdf.save(work)
    return work


def _open_source(source: Path) -> pymupdf.Document:
    """Scan-Datei als PDF öffnen (Bilder werden im Speicher umgewandelt)."""
    if source.suffix.lower() not in IMAGE_EXT:
        return pymupdf.open(source)
    with pymupdf.open(source) as img:
        return pymupdf.open("pdf", img.convert_to_pdf())


def _drop_own_text(doc: pymupdf.Document, b: dict) -> None:
    """Neue Analyse: Bobs frühere Texterkennung verwerfen, damit offene Seiten neu gelesen werden.

    Nur im geöffneten Dokument: die Seiten kommen frisch aus der Scan-Datei. Abgelegte Dokumente behalten ihren Text.
    """
    old, source = b["pages"] or [], Path(b["source_path"])
    filed = {i for d in (b["docs"] or {}).values() if d.get("filed") for i in d["pages"]}
    todo = [i for i, p in enumerate(old) if p.get("ocr_done") and i not in filed]
    if not todo or not _has_work_copy(b) or not ocr.available() or not source.exists():
        return
    with _open_source(source) as fresh:
        if not fresh.page_count == doc.page_count == len(old):
            return
        for i in todo:
            doc.delete_page(i)
            doc.insert_pdf(fresh, from_page=i, to_page=i, start_at=i)


def analyze(batch_id: int) -> None:
    """Stapel analysieren. Schon abgelegte Dokumente bleiben unverändert, nur die Seiten dazwischen werden neu bewertet."""
    b = db.get(batch_id)
    if not b:
        return
    s = config.load()
    db.update(batch_id, status=db.ANALYSE, error=None)
    try:
        ocr_copy = None
        with pymupdf.open(b["work_path"]) as doc:
            _drop_own_text(doc, b)
            pages = analyze_document(doc, s.blank_ink_ratio, s.blank_margin)
            if any(p.ocr_done for p in pages):
                # neue Textebene als Arbeitskopie sichern; das Original bleibt unberührt
                ocr_copy = work_dir() / f"{batch_id}.pdf"
                doc.save(ocr_copy.with_suffix(".tmp"), garbage=3, deflate=True)
        if ocr_copy:
            os.replace(ocr_copy.with_suffix(".tmp"), ocr_copy)
            db.update(batch_id, work_path=str(ocr_copy))
        for p, old in zip(pages, b["pages"] or []):
            # Text aus der eigenen Arbeitskopie: gilt weiter als eigene Texterkennung (siehe _ensure_ocr)
            p.ocr_done = p.ocr_done or bool(old.get("ocr_done") and p.text)
        layout = split.propose(pages)
        filed = {k: d for k, d in (b["docs"] or {}).items() if d.get("filed")}
        if filed:
            _keep_filed(layout, b["layout"], filed)
            # was du beim abgelegten Dokument zusammengeführt hast, gilt auch für ähnliche offene Seiten
            taken = {i for d in filed.values() for i in d["pages"]}
            for d in filed.values():
                if any(layout[i].get("joined") for i in d["pages"]):
                    similar.follow_example(layout, pages, d["pages"], taken)
        _length_hints(pages, layout)
        if ki_active():
            for entry in layout:
                if entry["unsure"] and entry["score"] is not None and not entry.get("user"):
                    entry["ki"] = "wartet"
        docs = build_docs(pages, layout, filed, b["scan_date"])
        db.update(batch_id, status=db.BEREIT, page_count=len(pages), pages=[p.to_dict() for p in pages],
                  layout=layout, docs=docs, ki_pending=_ki_count(layout, docs))
        shutil.rmtree(cache_dir(batch_id), ignore_errors=True)
        log.info("Stapel %s analysiert: %s Seiten, %s Dokumente", batch_id, len(pages), len(docs))
    except Exception as e:  # noqa: BLE001 – Fehler wird im Stapel angezeigt
        log.exception("Analyse von Stapel %s fehlgeschlagen", batch_id)
        db.update(batch_id, status=db.FEHLER, error=f"Analyse fehlgeschlagen: {e}")


def _keep_filed(layout: list[dict], old: list[dict], filed: dict[str, dict]) -> None:
    """Abgelegte Dokumente in die neue Aufteilung übernehmen: gleiche Seiten, gleiche Drehung, feste Grenzen."""
    if len(layout) != len(old):
        raise ValueError("Die Scan-Datei hat jetzt eine andere Seitenzahl als beim Ablegen")
    for d in filed.values():
        first, last = d["pages"][0], d["pages"][-1]
        end = last + 1
        while end < len(old) and old[end]["blank"] and old[end].get("user"):
            end += 1  # von dir entfernte Seiten dahinter bleiben entfernt
        for i in range(first, end):
            # "user": weder KI noch Seitenzahl-Hinweise dürfen die Stelle noch ändern
            layout[i] = {**old[i], "user": True, "ki": None if old[i].get("ki") == "wartet" else old[i].get("ki")}
        layout[first]["split_before"] = True
    taken = {i for d in filed.values() for i in d["pages"]}
    prev = None
    for i, e in enumerate(layout):
        if e["blank"]:
            continue
        if prev in taken and i not in taken:
            e.update(split_before=True, score=None, unsure=False, reasons=["Das Dokument davor ist schon abgelegt"])
        prev = i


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
    found = fieldrules.best_date(pages)
    d = found.value if found else None
    if found is None or found.score < fieldrules.MIN_SCORE:
        values: dict[str, Any] = {"date": scan_date, "date_source": "scan"}
    else:
        source = "dokument" if found.precision == "tag" else found.precision
        if found.unsure and source != "jahr":
            source = "unsicher"
        values = {"date": found.iso, "date_source": source}
    known, learned = archive.known_senders(s.archive_dir), rules.load()
    r = recognize.recognize(pages, s.categories, known, learned, doc_year=d.year if d else None)
    by_rule = _date_by_rule(pages, learned.date_rule(r.sender, r.doc_type))
    if by_rule:
        values.update(date=by_rule["date"], date_source=by_rule["date_source"])
        r = recognize.recognize(pages, s.categories, known, learned, doc_year=int(by_rule["date"][:4]))
        r.hints["date"] = by_rule["hint"]
    unsure = [f for f in FIELDS if f in r.unsure or not getattr(r, f)]
    values.update(sender=r.sender, category=r.category, subject=r.subject, doc_type=r.doc_type,
                  hints=r.hints, unsure=unsure, edited=[],
                  ki="wartet" if unsure and ki_active() else None,
                  auto={"raw_sender": r.raw_sender, "subject": r.subject, "doc_type": r.doc_type, "ctx": r.ctx},
                  duplicates=archive_index.find_duplicates("\n".join(p.text for p in pages)))
    return values


def _date_by_rule(pages: list[PageInfo], rule: dict | None) -> dict[str, str] | None:
    """Datum dort, wo der Nutzer es bei diesem Absender und Dokumenttyp markiert hat."""
    found = marks.find(pages, rule)
    if not found:
        return None
    return {"date": found.iso, "date_source": "regel" if rule["label"] else "stelle", "hint": marks.describe(rule)}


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


def resuggest(exclude: tuple[int, str] | None = None, hints: bool = False,
              renamed: tuple[str, str] | None = None, effects: list[dict] | None = None) -> int:
    """Nach dem Lernen: offene Dokumente mit den neuen Regeln neu vorschlagen.

    Geändert wird nur, was der Nutzer nicht selbst bearbeitet hat und was die Regeln jetzt sicher wissen.
    hints: auch gelernte Seitenzahlen auf unsichere Trennstellen anwenden (nur in Stapeln, aus denen
    noch nichts abgelegt ist). renamed: (alter, neuer) Absender einer Korrektur; Dokumente, die noch den
    alten Namen zeigen, bekommen den neuen auch dann, wenn die Regeln unsicher sind (z. B. Vorschlag der
    KI), bleiben aber zur Kontrolle markiert. effects: hier wird eingetragen, welche Vorschläge sich
    geändert haben (für _undo_effects). Liefert die Anzahl geänderter Stapel.
    """
    s = config.load()
    known = archive.known_senders(s.archive_dir)
    learned = rules.load()
    changed = 0
    with _mutex:
        for b in db.list_batches(include_done=False):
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
                doc_pages = [pages[i] for i in d["pages"]]
                old = _suggestion(d)

                def refresh() -> tuple[bool, str]:
                    try:
                        year = archive.parse_date(d["date"]).year if d.get("date") else None
                    except ValueError:
                        year = None
                    r = recognize.recognize(doc_pages, s.categories, known, learned, doc_year=year)
                    changed_here = False
                    for f in FIELDS:
                        new = getattr(r, f)
                        if f in d.get("edited", []) or not new or f in r.unsure or new == d.get(f):
                            continue
                        d[f] = new
                        d.setdefault("hints", {})[f] = r.hints.get(f, "gelernt")
                        if f in d.get("unsure", []):
                            d["unsure"].remove(f)
                        changed_here = True
                    if renamed and (not r.sender or "sender" in r.unsure) and _follow_rename(d, *renamed, learned):
                        changed_here = True
                    if _drop_sender_subject(d, doc_pages, learned):
                        changed_here = True
                    return changed_here, r.doc_type

                doc_changed, doc_type = refresh()
                by_rule = None
                if "date" not in d.get("edited", []):
                    by_rule = _date_by_rule(doc_pages, learned.date_rule(d.get("sender", ""), doc_type))
                if by_rule and (by_rule["date"], by_rule["date_source"]) != (d.get("date"), d.get("date_source")):
                    d["date"], d["date_source"] = by_rule["date"], by_rule["date_source"]
                    d.setdefault("hints", {})["date"] = by_rule["hint"]
                    refresh()  # der Betreff kann das Jahr enthalten
                    doc_changed = True
                if doc_changed and d.get("ki") == "wartet" and not d.get("unsure"):
                    d["ki"] = None  # nichts mehr offen: KI nicht mehr nötig
                if doc_changed and effects is not None:
                    effects.append({"batch": b["id"], "key": key, "old": old, "new": _suggestion(d)})
                dirty = dirty or doc_changed
            if dirty:
                changed += 1
                extra = {"layout": b["layout"]} if layout_changed else {}
                db.update(b["id"], docs=b["docs"], ki_pending=_ki_count(b["layout"], b["docs"]), **extra)
    return changed


def _suggestion(d: dict) -> dict[str, Any]:
    """Vorschläge eines Dokuments mit Herkunft und Unsicherheit, um sie später wiederherstellen zu können."""
    return {"values": {f: d.get(f, "") for f in ("date", *FIELDS)},
            "hints": {f: d.get("hints", {}).get(f) for f in ("date", *FIELDS)},
            "unsure": [f for f in FIELDS if f in d.get("unsure", [])],
            "date_source": d.get("date_source"), "old_sender": d.get("old_sender"), "ki": d.get("ki")}


def _undo_effects(effects: list[dict]) -> None:
    """Vorschläge zurücknehmen, die offene Dokumente durch eine Ablage bekommen haben.

    Was der Nutzer oder eine spätere Ablage inzwischen geändert hat, bleibt.
    """
    for e in effects:
        b = db.get(e["batch"])
        d = (b["docs"] or {}).get(e["key"]) if b and b["status"] == db.BEREIT else None
        if d is None or d.get("filed"):
            continue
        old, new = e["old"], e["new"]
        for f in ("date", *FIELDS):
            if (f in d.get("edited", []) or d.get(f, "") != new["values"][f]
                    or (old["values"][f], old["hints"][f]) == (new["values"][f], new["hints"][f])):
                continue
            d[f] = old["values"][f]
            hints = d.setdefault("hints", {})
            hints.pop(f, None)
            if old["hints"][f] is not None:
                hints[f] = old["hints"][f]
            if f == "date":
                d["date_source"] = old["date_source"]
                continue
            unsure = [x for x in d.get("unsure", []) if x != f]
            d["unsure"] = unsure + [f] if f in old["unsure"] else unsure
            if f == "sender":
                d.pop("old_sender", None)
                if old["old_sender"] is not None:
                    d["old_sender"] = old["old_sender"]
        if old["ki"] == "wartet" and d.get("ki") is None and d.get("unsure") and ki_active():
            d["ki"] = "wartet"
        db.update(b["id"], docs=b["docs"], ki_pending=_ki_count(b["layout"], b["docs"]))


def _same_name(a: str, b: str) -> bool:
    return bool(rules._norm(a)) and rules._norm(a) == rules._norm(b)


def _follow_rename(d: dict, old: str, new: str, learned: rules.Rules) -> bool:
    if "sender" in d.get("edited", []) or not _same_name(d.get("sender", ""), old) or _same_name(old, new):
        return False
    rule = learned.find(new)
    values = {"sender": new}
    if rule and rule.category and "category" not in d.get("edited", []):
        values["category"] = rule.category
    d["old_sender"] = d["sender"]  # damit die KI den verworfenen Namen nicht wieder einsetzt
    for f, v in values.items():
        d[f] = v
        d.setdefault("hints", {})[f] = "deine Korrektur"
        if f not in d.setdefault("unsure", []):
            d["unsure"].append(f)
    return True


def _drop_sender_subject(d: dict, pages: list[PageInfo], learned: rules.Rules) -> bool:
    """Nennt der vorgeschlagene Betreff nur den (inzwischen anderen) Absender, einen besseren suchen oder leeren."""
    source = d.get("hints", {}).get("subject", "")
    if "subject" in d.get("edited", []) or not source.startswith(("Überschrift", "Betreffzeile", "KI")):
        return False
    names = _sender_names(d.get("sender", ""), learned)
    if not rules.only_sender(d.get("subject", ""), names):
        return False
    d["subject"], hint = recognize.free_subject(pages[0], names) or ("", "")
    d["hints"].pop("subject")
    if hint:
        d["hints"]["subject"] = hint
    d.setdefault("auto", {})["subject"] = d["subject"]  # neuer Vorschlag, keine Eingabe: nicht als Vorlage lernen
    if "subject" not in d.setdefault("unsure", []):
        d["unsure"].append("subject")
    return True


def _sender_names(sender: str, learned: rules.Rules) -> list[str]:
    rule = learned.find(sender)
    return [n for n in (sender, *([rule.name, *rule.aliases] if rule else [])) if n]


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
    """Aufteilung des Nutzers übernehmen. Führt er Seiten zusammen, folgen ähnliche Seiten dahinter (auto_joined)."""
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
            entry["joined"] = old["split_before"] and not entry["split_before"] and entry["blank"] == old["blank"]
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
    joined = [i for i, e in enumerate(layout) if e.get("joined") and old_layout[i]["split_before"]]
    fixed = {i for d in b["docs"].values() if d.get("filed") or d.get("edited") for i in d["pages"]}
    auto: list[int] = []
    for i in joined:
        example = next((g for g in split.groups(layout) if i in g), [])
        auto += similar.follow_example(layout, pages, example, fixed, start=i)
    docs = build_docs(pages, layout, b["docs"], b["scan_date"])
    db.update(batch_id, layout=layout, docs=docs, ki_pending=_ki_count(layout, docs))
    return {**db.get(batch_id), "auto_joined": auto}


def set_fields(batch_id: int, key: str, values: dict) -> dict:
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
                if k == "sender" and k not in edited:
                    doc["old_sender"] = doc.get(k, "")  # Vorschlag vor der Korrektur
                doc[k] = v
                if k not in edited:
                    edited.append(k)
                if k in doc.get("unsure", []):
                    doc["unsure"].remove(k)
                doc.setdefault("hints", {})[k] = "von dir"
                if k == "date":
                    doc["date_source"] = "nutzer"
                    doc.pop("date_mark", None)  # von Hand geändert: die Markierung gilt nicht mehr
                if k == "sender":
                    _drop_sender_subject(doc, [PageInfo.from_dict(b["pages"][doc["pages"][0]])], rules.load())
        db.update(batch_id, docs=b["docs"])
        return db.get(batch_id)


def mark_date(batch_id: int, key: str, index: int, box: tuple[float, float, float, float]) -> dict:
    """Datum aus dem im Scan markierten Rahmen übernehmen; die Regel dazu wird beim Ablegen gelernt.

    box: x0, y0, x1, y1 als Anteil des Seitenbilds, wie es render_page liefert.
    """
    with _mutex:
        b = _ready_batch(batch_id)
        doc = b["docs"].get(key)
        if doc is None or index not in doc["pages"]:
            raise ConflictError("Die Seite gehört nicht zu diesem Dokument")
        if doc.get("filed"):
            raise ConflictError("Dokument ist bereits abgelegt")
        with pymupdf.open(b["work_path"]) as pdf:
            page = pdf[index]
            page_rotation = page.rotation  # fehlt in Analysen älterer Versionen
            w, h = page.rect.width, page.rect.height
            rect = pymupdf.Rect(box[0] * w, box[1] * h, box[2] * w, box[3] * h) * page.derotation_matrix
            rect.normalize()
            words = [x[4] for x in page.get_text("words") if _mostly_inside(pymupdf.Rect(x[:4]), rect)]
        found = marks.read_box(" ".join(words))
        if not found:
            raise MarkError("Im Rahmen ist kein Datum zu lesen. Zieh ihn etwas größer oder trag das Datum von Hand ein."
                            if words else "Im Rahmen wurde kein Text erkannt. Trag das Datum bitte von Hand ein.")
        if len(found) > 1:
            raise MarkError("Im Rahmen stehen mehrere Datumsangaben. Zieh ihn nur um das richtige Datum.")
        info = PageInfo.from_dict(b["pages"][index])
        info.pdf_rotation = page_rotation
        value, rule = marks.make_rule(info, doc["pages"].index(index), found[0][0], tuple(rect))
        _set_marked(doc, value, rule)
        db.update(batch_id, docs=b["docs"])
        return db.get(batch_id)


def _mostly_inside(word: pymupdf.Rect, rect: pymupdf.Rect) -> bool:
    """Wort zählt, wenn mindestens ein Drittel davon im Rahmen liegt (knapp gezogene Rahmen)."""
    part = pymupdf.Rect(word) & rect
    return not part.is_empty and part.get_area() >= word.get_area() / 3


def _set_marked(doc: dict, value: str, rule: dict | None) -> None:
    doc["date"], doc["date_source"] = value, "markiert"
    doc["date_mark"] = rule
    if "date" not in doc.setdefault("edited", []):
        doc["edited"].append("date")
    doc.setdefault("hints", {})["date"] = marks.describe(rule) if rule else ""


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
    doc["filed_stat"] = archive.fingerprint(target)
    doc["filed_at"] = datetime.now().isoformat(timespec="seconds")
    doc["ki"] = None
    db.update(batch_id, docs=b["docs"], ki_pending=_ki_count(b["layout"], b["docs"]))
    log.info("Abgelegt: %s", target)
    _learn_from(b, key, doc, target)
    _finish_if_done(batch_id)
    return db.get(batch_id)


def _learn_from(b: dict, key: str, doc: dict, target: Path) -> None:
    """Aus dem abgelegten Dokument lernen; Fehler hier dürfen die Ablage nie verhindern."""
    try:
        pages = [PageInfo.from_dict(b["pages"][i]) for i in doc["pages"]]
        learned = rules.load()
        auto = doc.get("auto") or {}
        ids = rules.extract_identifiers(recognize.letterhead_and_footer_text(pages[0]))
        old = learned.find(doc.get("sender", ""))
        before = old.typical_pages(auto.get("doc_type")) if old else None
        corrected = set(FIELDS) & set(doc.get("edited", []))
        renamed = "sender" in corrected and (
            recognize._norm(auto.get("raw_sender") or "") in recognize.printed_senders(pages[0]))
        source = {"final": {f: doc.get(f, "") for f in FIELDS}, "auto": auto, "identifiers": sorted(ids),
                  "renamed": renamed, "pages": len(doc["pages"]), "date_mark": doc.get("date_mark")}
        rule, change = rules.learn_filed(learned, source)
        after = rule.typical_pages(auto.get("doc_type")) if rule else None
        rules.save(learned)
        entry = {"input": source, "change": change, "effects": [], "example": None}
        learnlog.add(b["id"], key, entry)
        archive_index.add(target, "\n".join(p.text for p in pages))
        entry["example"] = examples.add(pages[0].text, doc.get("sender", ""), doc.get("category", ""), doc.get("subject", ""))
        swap = (doc["old_sender"], doc["sender"]) if "sender" in corrected and doc.get("old_sender") else None
        resuggest(hints=after is not None and after != before, renamed=swap,
                  effects=entry["effects"])
        learnlog.add(b["id"], key, entry)
        if corrected:
            _ki_again(b["id"])
    except Exception:  # noqa: BLE001
        log.exception("Lernen aus %s fehlgeschlagen", target)


def _ki_again(batch_id: int) -> None:
    """Nach einer Korrektur: was im Stapel noch unsicher ist, prüft die KI erneut.

    Das eben abgelegte Dokument bekommt sie dabei als Beispiel mit.
    """
    if not ki_active():
        return
    b = db.get(batch_id)
    for d in b["docs"].values():
        if not d.get("filed") and d.get("ki") in ("fertig", "fehler") and set(d.get("unsure", [])) - set(d.get("edited", [])):
            d["ki"] = "wartet"
    db.update(batch_id, docs=b["docs"], ki_pending=_ki_count(b["layout"], b["docs"]))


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


def unfile(batch_id: int, key: str) -> tuple[dict, list[str]]:
    with _mutex:
        return _unfile(batch_id, key)


def _unfile(batch_id: int, key: str) -> tuple[dict, list[str]]:
    """Ablegen rückgängig machen: PDF aus dem Archiv nehmen, Gelerntes zurücknehmen, Dokument wieder öffnen.

    Die Felder bleiben, wie sie beim Ablegen waren. Liefert den Stapel und Hinweise für den Nutzer.
    """
    b = db.get(batch_id)
    doc = (b["docs"] or {}).get(key) if b else None
    if doc is None:
        raise ConflictError("Dokument nicht gefunden")
    if not doc.get("filed") or b["status"] not in (db.BEREIT, db.ABGELEGT):
        raise ConflictError("Dokument ist nicht abgelegt")
    source = Path(b["source_path"])
    if not source.exists():
        raise ConflictError(f"Die Scan-Datei ist nicht mehr vorhanden: {source}")

    # Alles, was scheitern oder dauern kann, zuerst: bis hier ist noch nichts verändert
    if not _has_work_copy(b) and source.suffix.lower() in IMAGE_EXT:
        b["work_path"] = str(_image_to_pdf(batch_id, source))
    b["work_path"] = str(_ensure_ocr(b, Path(b["work_path"]), doc["pages"]))

    target, notes = Path(doc["filed"]), []
    parked, changed = _take_from_archive(target, doc.get("filed_stat"))
    values: dict[str, Any] = {}
    try:
        if b["status"] == db.ABGELEGT:
            values = _source_back(b)
        values.setdefault("work_path", b["work_path"])
        doc["filed"] = None
        doc.pop("filed_at", None)
        doc.pop("filed_stat", None)
        db.update(batch_id, status=db.BEREIT, docs=b["docs"], ki_pending=_ki_count(b["layout"], b["docs"]), **values)
    except Exception:
        # nichts halb zurücknehmen: Dokument bleibt abgelegt
        if parked and not target.exists():
            shutil.move(str(parked), str(target))
        if "source_path" in values and not source.exists():
            shutil.move(values["source_path"], str(source))
        raise

    if parked is None:
        notes.append("Das PDF lag nicht mehr im Archiv. Falls du es verschoben hast, lösche es dort selbst.")
    elif changed:
        notes.append(f"Das PDF könnte seit dem Ablegen verändert worden sein und liegt deshalb jetzt unter {parked}.")
    else:
        try:
            parked.unlink()
        except OSError:
            log.warning("Konnte %s nicht löschen", parked)
    try:
        target.parent.rmdir()  # nur wenn leer: sonst gilt ein vertippter Absender weiter als bekannt
    except OSError:
        pass
    log.info("Ablegen rückgängig gemacht: %s", target)
    if not _unlearn(batch_id, key, target):
        notes.append("Was Bob daraus gelernt hat, ließ sich nicht zurücknehmen. "
                     "Prüfe bei Bedarf Einstellungen → Regeln.")
    return db.get(batch_id), notes


def _take_from_archive(target: Path, stat: list[int] | None) -> tuple[Path | None, bool]:
    """Abgelegtes PDF beiseitelegen. Liefert (neuer Ort oder None, vielleicht verändert?).

    Ein unverändertes PDF entsteht aus dem Scan jederzeit neu und wird am Ende gelöscht. Ist es verändert oder
    stammt es aus einer Version ohne Vergleichswert, kommt es nach Verworfen, damit nichts verloren geht.
    """
    if not target.exists():
        if len(target.parents) > 2 and not target.parents[2].is_dir():
            raise ConflictError(f"Archivordner ist nicht erreichbar: {target.parents[2]}")
        return None, False
    try:
        if stat and archive.fingerprint(target) == list(stat):
            parked = target.with_name(f".{os.getpid()}-{datetime.now():%H%M%S%f}.bobtmp")
            os.rename(target, parked)
            return parked, False
        inbox = config.load().inbox_dir
        if not inbox or not Path(inbox).is_dir():
            raise ConflictError("Eingangsordner ist nicht eingerichtet oder nicht erreichbar")
        return archive.set_aside(target, inbox), True
    except PermissionError as e:
        raise ConflictError(f"{target.name} ist gerade geöffnet oder gesperrt. "
                            "Schließe die Datei und versuche es noch einmal.") from e


def _ensure_ocr(b: dict, work: Path, indexes: list[int]) -> Path:
    """Nach Abschluss eines Stapels ist die Arbeitskopie mit eigener Texterkennung weg: für diese Seiten nachholen."""
    todo = [i for i in indexes if b["pages"][i].get("ocr_done")]
    if not todo:
        return work
    out = work_dir() / f"{b['id']}.pdf"
    tmp = out.with_suffix(".tmp")
    with pymupdf.open(work) as doc:
        todo = [i for i in todo if not doc[i].get_text("text").strip()]
        if not todo:
            return work
        for i in todo:
            ocr.apply(doc[i])
        doc.save(tmp, garbage=3, deflate=True)
    os.replace(tmp, out)
    return out


def _unlearn(batch_id: int, key: str, target: Path) -> bool:
    """Gelerntes aus einer Ablage zurücknehmen; Fehler hier dürfen das Rückgängigmachen nicht verhindern."""
    try:
        archive_index.remove(target)
        _forget_duplicate(str(target))
        found = learnlog.get(batch_id, key)
        if not found:
            return False  # mit einer älteren Version abgelegt
        entry_id, entry = found
        if entry["example"]:
            examples.remove(entry["example"])
        ok = learnlog.take_back(entry_id, entry)
        if ok:
            _undo_effects(entry["effects"])
            resuggest(exclude=(batch_id, key))
        return ok
    except Exception:  # noqa: BLE001
        log.exception("Gelerntes aus %s ließ sich nicht zurücknehmen", target)
        return False


def _forget_duplicate(path: str) -> None:
    """Offene Dokumente nicht mehr vor einer Dublette warnen, die es im Archiv nicht mehr gibt."""
    for b in db.list_batches(status=db.BEREIT):
        dirty = False
        for d in b["docs"].values():
            left = [x for x in d.get("duplicates") or [] if x["path"] != path]
            if len(left) != len(d.get("duplicates") or []):
                d["duplicates"], dirty = left, True
        if dirty:
            db.update(b["id"], docs=b["docs"])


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


def _has_work_copy(b: dict) -> bool:
    work = Path(b["work_path"])
    return work.parent == work_dir() and work.exists()


def _source_back(b: dict) -> dict[str, Any]:
    """Weggeräumtes Original zurück in den Eingang holen. Liefert die geänderten Pfade des Stapels."""
    source = Path(b["source_path"])
    s = config.load()
    values: dict[str, Any] = {}
    if s.inbox_dir and Path(s.inbox_dir).is_dir() and source.parent.resolve() != Path(s.inbox_dir).resolve():
        moved = archive.move_back(source, s.inbox_dir)
        values["source_path"] = str(moved)
        if b["work_path"] == b["source_path"]:
            values["work_path"] = str(moved)
        source = moved
    if not _has_work_copy(b) and source.suffix.lower() in IMAGE_EXT:
        values["work_path"] = str(_image_to_pdf(b["id"], source))
    return values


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
    own_copy = _has_work_copy(b)
    values = _source_back(b)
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
    """Offene Dokumente des Stapels neu analysieren lassen; abgelegte bleiben (siehe analyze)."""
    with _mutex:
        b = db.get(batch_id)
        if not b:
            raise ConflictError("Stapel nicht gefunden")
        if b["status"] not in (db.BEREIT, db.FEHLER):
            raise ConflictError(f"Stapel ist im Status '{b['status']}'")
        db.update(batch_id, status=db.NEU, ki_pending=0)


def reanalyze_all() -> int:
    """Alle Stapel mit offenen Dokumenten neu analysieren lassen. Liefert deren Anzahl."""
    count = 0
    with _mutex:
        for b in db.list_batches(include_done=False):
            docs = (b["docs"] or {}).values()
            if b["status"] not in (db.BEREIT, db.FEHLER) or (docs and all(d.get("filed") for d in docs)):
                continue
            reanalyze(b["id"])
            count += 1
    return count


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
        # eigene frühere Antworten nicht als Vorschlag der Regeln ausgeben
        by_rules = {f: doc.get(f, "") for f in FIELDS if doc.get("hints", {}).get(f) != "KI"}
        res = ai.suggest_fields(llm.llm, text, s.categories, known_names, by_rules,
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
        learned = rules.load()
        for f in FIELDS:  # der Absender kommt zuerst: am Betreff wird er schon gebraucht
            new = res.get(f, "")
            if f == "subject" and rules.only_sender(new, [n for s_ in (res.get("sender", ""), d.get("sender", ""))
                                                          for n in _sender_names(s_, learned)]):
                continue                        # der Absender ist kein Betreff
            if not new or f in d.get("edited", []) or f not in d.get("unsure", []):
                continue
            if f == "sender" and _same_name(new, d.get("old_sender", "")):
                continue                        # diesen Namen hat der Nutzer schon korrigiert
            if new == d.get(f):
                if d["hints"].get(f) == "KI":
                    continue                    # nur dieselbe Antwort wie beim letzten Mal
                d["unsure"].remove(f)           # Regel und KI sind sich einig
                d["hints"][f] = d["hints"].get(f, "Regel") + " + KI"
            else:
                d[f] = new
                d.setdefault("hints", {})[f] = "KI"
        _drop_sender_subject(d, [pages[i] for i in d["pages"]], learned)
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
        "auto_joined": b.get("auto_joined", []),
    }


def batch_summary(b: dict) -> dict:
    docs = (b.get("docs") or {}).values()
    return {
        "id": b["id"], "filename": b["filename"], "status": b["status"], "error": b["error"],
        "page_count": b["page_count"], "created_at": b["created_at"], "updated_at": b["updated_at"],
        "doc_count": len(docs), "filed_count": sum(1 for d in docs if d.get("filed")),
        "ki_pending": b.get("ki_pending", 0),
    }
