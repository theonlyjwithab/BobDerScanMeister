"""Hintergrund-Thread: überwacht den Eingangsordner und analysiert neue Stapel nacheinander."""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from bob import archive_index, config, db, llm, service

log = logging.getLogger("bob")

POLL_SECONDS = 3.0
INDEX_EVERY = 600.0   # Archiv-Index alle 10 Minuten abgleichen (findet auch von Hand abgelegte PDFs)
STABLE_SECONDS = 4.0  # so lange muss eine Datei unverändert sein, bevor sie verarbeitet wird


class Worker:
    def __init__(self) -> None:
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._seen: dict[str, tuple[int, float, float]] = {}  # Pfad -> (Größe, mtime, seit)
        self.current: str | None = None
        self.last_error: str | None = None
        self._indexed: tuple[str, float] = ("", 0.0)  # (Archivordner, Zeitpunkt)

    def start(self) -> None:
        db.reset_stuck()
        self._thread = threading.Thread(target=self._run, name="bob-worker", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=30)
        llm.llm.stop()

    def wake(self) -> None:
        self._wake.set()

    def status(self) -> dict:
        return {"current": self.current, "last_error": self.last_error,
                "ki_open": db.ki_open_count(), "ki_running": llm.llm.running}

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.scan_inbox()
                while not self._stop.is_set() and (batch := db.next_new()):
                    self.current = f"Analysiere {batch['filename']}"
                    service.analyze(batch["id"])
                    self.current = None
                # KI-Aufgaben einzeln abarbeiten; neue Scans haben Vorrang (Analyse ist schnell)
                while (not self._stop.is_set() and service.ki_active() and not db.next_new()
                       and (batch := db.next_ki())):
                    self.current = f"KI prüft {batch['filename']} (noch {batch['ki_pending']})"
                    service.ki_step(batch["id"])
                    self.current = None
                    self.scan_inbox()
                self.refresh_index()
                llm.llm.stop_if_idle()
                self.last_error = None
            except Exception as e:  # noqa: BLE001 – der Thread darf nie sterben
                log.exception("Fehler in der Hintergrundverarbeitung")
                self.last_error = str(e)
                self.current = None
            self._wake.wait(POLL_SECONDS)
            self._wake.clear()

    def refresh_index(self) -> None:
        archive_dir = config.load().archive_dir
        if not archive_dir:
            return
        folder, when = self._indexed
        if folder == archive_dir and time.time() - when < INDEX_EVERY:
            return
        self.current = "Lese Archiv für die Dubletten-Suche"
        interrupted = lambda: self._stop.is_set() or db.next_new() is not None  # noqa: E731
        try:
            archive_index.refresh(archive_dir, should_stop=interrupted)
        finally:
            self.current = None
        if not interrupted():  # unterbrochen: beim nächsten Durchlauf weitermachen
            self._indexed = (archive_dir, time.time())

    def scan_inbox(self) -> None:
        s = config.load()
        if not s.inbox_dir:
            return
        inbox = Path(s.inbox_dir)
        if not inbox.is_dir():
            self.last_error = f"Eingangsordner nicht erreichbar: {inbox}"
            return
        active = db.active_source_paths()
        now = time.time()
        present = set()
        for path in sorted(inbox.iterdir()):
            if not path.is_file() or path.suffix.lower() not in service.SUPPORTED_EXT:
                continue
            key = str(path)
            present.add(key)
            if key in active:
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            prev = self._seen.get(key)
            if prev is None or prev[:2] != (st.st_size, st.st_mtime):
                self._seen[key] = (st.st_size, st.st_mtime, now)
                continue
            if now - prev[2] < STABLE_SECONDS or not _readable(path):
                continue
            service.register(path)
            self._seen.pop(key, None)
        for key in list(self._seen):
            if key not in present:
                del self._seen[key]


def _readable(path: Path) -> bool:
    """Der Scanner schreibt nicht mehr: Datei lässt sich zum Schreiben öffnen (Windows sperrt sonst)."""
    try:
        with open(path, "r+b"):
            return True
    except OSError:
        return False


worker = Worker()
