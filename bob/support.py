"""Protokoll für die Fernhilfe: eine Zip-Datei, die man per Mail schicken kann.

Enthält die Protokolle, die Einstellungen und ein paar Angaben zum System, aber keine Dokumente
und nicht die Datenbank. Die Protokolle nennen Dateinamen und Ordner abgelegter Dokumente.
"""
from __future__ import annotations

import io
import platform
import sys
import zipfile
from collections import Counter
from datetime import datetime

from bob import __version__, archive_index, config, db, llm, updates
from bob.analysis import ocr

LOGS = ("bob.log", "bob.log.1", "bob.log.2", "bob.log.3", "update.log", "llama.log")
MAX_LOG = 3_000_000  # je Datei; längere werden auf das Ende gekürzt


def _info() -> str:
    s = config.load()
    batches = Counter(b["status"] for b in db.list_batches())
    lines = [
        f"BobDerScanmeister {__version__}",
        f"Erstellt: {datetime.now().isoformat(timespec='seconds')}",
        f"Installiert: {'ja' if updates.installed() else 'nein (Entwicklungsumgebung)'}",
        f"Update-Schlüssel: {'ja' if updates.status()['key'] else 'nein'}",
        f"Windows: {platform.platform()}",
        f"Python: {sys.version.split()[0]} ({sys.executable})",
        f"Programmordner: {updates.app_root()}",
        f"Datenordner: {config.data_dir()}",
        f"Eingangsordner: {s.inbox_dir}",
        f"Archivordner: {s.archive_dir}",
        f"Texterkennung: {'ja' if ocr.available() else 'nein'}",
        f"KI: {'ja' if llm.available() else 'nein'}, eingeschaltet: {s.llm_enabled}, Grafik: {s.llm_gpu}",
        f"Stapel: {dict(batches)}",
        f"Archiv-Index: {archive_index.count()} Dateien",
    ]
    return "\n".join(lines) + "\n"


def bundle() -> bytes:
    buf = io.BytesIO()
    data = config.data_dir()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("system.txt", _info())
        settings = config.settings_path()
        if settings.exists():
            z.write(settings, "settings.yaml")
        for name in LOGS:
            p = data / name
            if p.exists():
                raw = p.read_bytes()
                z.writestr(name, raw[-MAX_LOG:] if len(raw) > MAX_LOG else raw)
    return buf.getvalue()


def filename() -> str:
    return f"Bob-Protokoll-{datetime.now():%Y-%m-%d}.zip"
