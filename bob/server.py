"""Lokaler Webserver (nur 127.0.0.1): Schnittstelle für die Prüf-Vorschau."""
from __future__ import annotations

import os
import subprocess
import sys
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import date
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from bob import __version__, archive, archive_index, config, db, llm, rules, service, stats, support, updates
from bob.analysis import ocr
from bob.worker import worker

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    updates.load_result()
    worker.start()
    yield
    worker.stop()


class _RevalidatedStatic(StaticFiles):
    """Oberfläche immer frisch: der Browser fragt jedes Mal nach (dank ETag meist nur „304 unverändert“)."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


app = FastAPI(title="BobDerScanmeister", lifespan=lifespan)
app.mount("/static", _RevalidatedStatic(directory=STATIC), name="static")


@app.get("/favicon.png", include_in_schema=False)
def favicon():
    return Response(_favicon_png(), media_type="image/png", headers={"Cache-Control": "max-age=86400"})


@lru_cache(maxsize=1)
def _favicon_png() -> bytes:
    import io

    from bob import icon
    buf = io.BytesIO()
    icon.make(64).save(buf, format="PNG")
    return buf.getvalue()


def _batch_or_404(batch_id: int) -> dict:
    b = db.get(batch_id)
    if not b:
        raise HTTPException(404, "Stapel nicht gefunden")
    return b


def _conflict(fn, *args):
    try:
        return fn(*args)
    except service.ConflictError as e:
        raise HTTPException(409, str(e)) from e
    except archive.FilingError as e:
        raise HTTPException(422, str(e)) from e
    except OSError as e:
        raise HTTPException(500, f"Dateifehler: {e}") from e


@app.get("/")
def index():
    # Versionsnummer je Datei anhängen, damit nach einem Update nie eine alte Oberfläche aus dem Cache kommt
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    for name in ("app.js", "style.css"):
        html = html.replace(f"/static/{name}\"", f"/static/{name}?v={(STATIC / name).stat().st_mtime_ns}\"")
    return Response(html, media_type="text/html", headers={"Cache-Control": "no-store"})


# --------------------------------------------------------------------------- Status & Einstellungen

@app.get("/api/status")
def status():
    s = config.load()
    return {
        "version": __version__,
        "configured": s.configured,
        "inbox_ok": bool(s.inbox_dir) and Path(s.inbox_dir).is_dir(),
        "archive_ok": bool(s.archive_dir) and Path(s.archive_dir).is_dir(),
        "ocr_available": ocr.available(),
        "ki": {"available": llm.available(), "enabled": s.llm_enabled,
               "model": llm.model_path().name if llm.model_path() else None},
        "worker": worker.status(),
        "archive_indexed": archive_index.count(),
        "open_count": sum(1 for b in db.list_batches(include_done=False) if b["status"] == db.BEREIT),
        "update": updates.status(),
    }


# --------------------------------------------------------------------------- Updates & Fernhilfe

def _update_error(fn, *args):
    try:
        return fn(*args)
    except updates.UpdateError as e:
        raise HTTPException(422, str(e)) from e


@app.post("/api/update")
async def upload_update(request: Request):
    """Update-Datei als Rohdaten (Body) prüfen und bereitlegen; eingespielt wird erst mit /apply."""
    data = await request.body()
    return _update_error(updates.stage, data)


@app.delete("/api/update")
def discard_update():
    updates.discard()
    return {"ok": True}


@app.post("/api/update/apply")
def apply_update(request: Request):
    return _update_error(updates.apply, request.url.port or config.load().port)


@app.post("/api/update/dismiss")
def dismiss_update_result():
    updates.dismiss_result()
    return {"ok": True}


@app.get("/api/support")
def support_bundle():
    return Response(support.bundle(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{support.filename()}"'})


@app.get("/api/stats")
def statistics():
    return stats.compute(db.list_batches(), date.today(), archive_index.count())


class SettingsIn(BaseModel):
    inbox_dir: str
    archive_dir: str
    categories: list[str]
    blank_ink_ratio: float | None = None
    llm_enabled: bool | None = None
    llm_gpu: bool | None = None


@app.get("/api/settings")
def get_settings():
    return asdict(config.load())


@app.put("/api/settings")
def put_settings(body: SettingsIn):
    s = config.load()
    inbox, archive_dir = body.inbox_dir.strip(), body.archive_dir.strip()
    for label, p in (("Eingangsordner", inbox), ("Archivordner", archive_dir)):
        if p and not Path(p).is_dir():
            raise HTTPException(422, f"{label} existiert nicht: {p}")
    if inbox and archive_dir and Path(inbox).resolve() == Path(archive_dir).resolve():
        raise HTTPException(422, "Eingangs- und Archivordner müssen verschieden sein")
    cats = []
    for c in body.categories:
        c = archive.clean_part(c)
        if c and c not in cats:
            cats.append(c)
    if not cats:
        raise HTTPException(422, "Mindestens eine Kategorie ist nötig")
    new = config.Settings(**{**asdict(s), "inbox_dir": inbox, "archive_dir": archive_dir, "categories": cats})
    if body.blank_ink_ratio is not None:
        new.blank_ink_ratio = max(0.0, min(body.blank_ink_ratio, 0.1))
    if body.llm_enabled is not None:
        new.llm_enabled = body.llm_enabled
    if body.llm_gpu is not None:
        if new.llm_gpu != body.llm_gpu:
            llm.llm.stop()  # beim nächsten Einsatz mit der neuen Einstellung starten
        new.llm_gpu = body.llm_gpu
    config.save(new)
    worker.wake()
    return asdict(new)


PICK_FOLDER_PS = r"""
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
Add-Type -AssemblyName System.Windows.Forms
$owner = New-Object System.Windows.Forms.Form -Property @{TopMost = $true; ShowInTaskbar = $false}
$dlg = New-Object System.Windows.Forms.FolderBrowserDialog
$dlg.Description = 'Ordner für BobDerScanmeister wählen'
$dlg.ShowNewFolderButton = $true
if ($env:BOB_START_DIR -and (Test-Path -LiteralPath $env:BOB_START_DIR)) { $dlg.SelectedPath = $env:BOB_START_DIR }
if ($dlg.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { [Console]::Out.Write($dlg.SelectedPath) }
"""


class PickBody(BaseModel):
    start: str = ""


@app.post("/api/pick-folder")
def pick_folder(body: PickBody | None = None):
    """Öffnet den Windows-Ordnerdialog (der Server läuft auf demselben PC)."""
    if sys.platform != "win32":
        raise HTTPException(501, "Ordnerdialog gibt es nur unter Windows")
    env = {**os.environ, "BOB_START_DIR": body.start if body else ""}
    try:
        r = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-ExecutionPolicy", "Bypass",
             "-Command", PICK_FOLDER_PS],
            capture_output=True, env=env, timeout=600, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise HTTPException(500, f"Ordnerdialog ließ sich nicht öffnen: {e}") from e
    path = r.stdout.decode("utf-8", "replace").strip()
    return {"path": str(Path(path)) if path else ""}


@app.get("/api/senders")
def senders():
    return archive.known_senders(config.load().archive_dir)


# --------------------------------------------------------------------------- Stapel

@app.get("/api/batches")
def batches(all: bool = False, status: str | None = None):
    return [service.batch_summary(b) for b in db.list_batches(include_done=all, status=status)]


@app.get("/api/batches/{batch_id}")
def batch(batch_id: int):
    return service.batch_view(_batch_or_404(batch_id))


class LayoutIn(BaseModel):
    layout: list[dict]


@app.put("/api/batches/{batch_id}/layout")
def put_layout(batch_id: int, body: LayoutIn):
    _batch_or_404(batch_id)
    return service.batch_view(_conflict(service.set_layout, batch_id, body.layout))


class FieldsIn(BaseModel):
    date: str | None = None
    subject: str | None = None
    category: str | None = None
    sender: str | None = None
    apply_to_open: bool = False  # Eingabe fertig: offene Dokumente gleich neu vorschlagen


@app.put("/api/batches/{batch_id}/docs/{key}")
def put_fields(batch_id: int, key: str, body: FieldsIn):
    _batch_or_404(batch_id)
    values = body.model_dump(exclude_none=True, exclude={"apply_to_open"})
    return service.batch_view(_conflict(service.set_fields, batch_id, key, values, body.apply_to_open))


@app.post("/api/batches/{batch_id}/docs/{key}/file")
def file_doc(batch_id: int, key: str):
    _batch_or_404(batch_id)
    return service.batch_view(_conflict(service.file_doc, batch_id, key))


@app.post("/api/batches/{batch_id}/file-all")
def file_all(batch_id: int):
    _batch_or_404(batch_id)
    b, errors = _conflict(service.file_all, batch_id)
    return {"batch": service.batch_view(b), "errors": errors}


@app.post("/api/batches/{batch_id}/discard")
def discard(batch_id: int):
    _batch_or_404(batch_id)
    return service.batch_view(_conflict(service.discard, batch_id))


@app.post("/api/batches/{batch_id}/restore")
def restore(batch_id: int):
    _batch_or_404(batch_id)
    b = _conflict(service.restore, batch_id)
    worker.wake()  # falls neu analysiert oder von der KI weitergeprüft werden muss
    return service.batch_view(b)


@app.post("/api/batches/{batch_id}/reanalyze")
def reanalyze(batch_id: int):
    _batch_or_404(batch_id)
    _conflict(service.reanalyze, batch_id)
    worker.wake()
    return {"ok": True}


@app.get("/api/batches/{batch_id}/pages/{index}.png")
def page_image(batch_id: int, index: int, w: int = 220):
    b = _batch_or_404(batch_id)
    if not b["page_count"] or not 0 <= index < b["page_count"]:
        raise HTTPException(404, "Seite nicht gefunden")
    path = service.render_page(batch_id, index, w)
    return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})


# --------------------------------------------------------------------------- Gelernte Regeln

class SenderRuleIn(BaseModel):
    name: str
    category: str = ""
    aliases: list[str] = []
    identifiers: list[str] = []
    subjects: dict[str, dict] = {}
    pages: dict[str, list[int]] = {}
    count: int = 0


@app.get("/api/rules")
def get_rules():
    return asdict(rules.load())


@app.put("/api/rules/senders/{name}")
def put_sender_rule(name: str, body: SenderRuleIn):
    with service._mutex:
        return _put_sender_rule(name, body)


def _put_sender_rule(name: str, body: SenderRuleIn):
    r = rules.load()
    rule = next((x for x in r.senders if x.name == name), None)
    if rule is None:
        raise HTTPException(404, "Regel nicht gefunden")
    new_name = archive.clean_part(body.name)
    if not new_name:
        raise HTTPException(422, "Name fehlt")
    other = r.find(new_name)
    if other is not None and other is not rule:
        raise HTTPException(409, f"Es gibt schon eine Regel für '{other.name}'")
    rule.name = new_name
    rule.category = body.category
    rule.aliases = [a for a in dict.fromkeys(x.strip() for x in body.aliases) if a]
    rule.identifiers = [i for i in dict.fromkeys(x.strip() for x in body.identifiers) if i]
    rule.subjects = {k: v for k, v in body.subjects.items() if isinstance(v, dict) and v.get("template")}
    rule.pages = rules.clean_pages(body.pages)
    rules.save(r)
    service.resuggest()
    return asdict(r)


@app.delete("/api/rules/senders/{name}")
def delete_sender_rule(name: str):
    with service._mutex:
        return _delete_sender_rule(name)


def _delete_sender_rule(name: str):
    r = rules.load()
    r.senders = [x for x in r.senders if x.name != name]
    rules.save(r)
    return asdict(r)


@app.get("/api/rules/export")
def export_rules():
    return Response(rules.dump(rules.load()), media_type="application/x-yaml",
                    headers={"Content-Disposition": 'attachment; filename="bob-regeln.yaml"'})


class ImportIn(BaseModel):
    yaml: str
    mode: str = "merge"  # merge | replace


@app.post("/api/rules/import")
def import_rules(body: ImportIn):
    with service._mutex:
        return _import_rules(body)


def _import_rules(body: ImportIn):
    try:
        incoming = rules.parse(body.yaml)
    except Exception as e:  # noqa: BLE001 – YAML-Fehler verständlich melden
        raise HTTPException(422, f"Datei ist keine gültige Regeldatei: {e}") from e
    result = incoming if body.mode == "replace" else rules.merge(rules.load(), incoming)
    rules.save(result)
    service.resuggest()
    return asdict(result)
