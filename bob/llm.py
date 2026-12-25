"""Lokale KI über llama.cpp (llama-server), mitgeliefert in vendor/.

Der Server wird bei Bedarf gestartet, lauscht nur auf 127.0.0.1 und wird nach einer Leerlaufzeit
beendet, damit der Arbeitsspeicher frei wird. Es werden keine Daten ins Netz geschickt.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from bob import config

log = logging.getLogger("bob")

ROOT = Path(__file__).resolve().parents[1]


def vendor_dir() -> Path:
    return Path(os.environ.get("BOB_VENDOR_DIR", ROOT / "vendor"))

PORT = int(os.environ.get("BOB_LLM_PORT", "8797"))  # eigener Port z. B. für Messungen neben einem laufenden Bob
IDLE_SECONDS = 600
START_TIMEOUT = 180


class LLMError(Exception):
    pass


def _kill_with_parent(proc: subprocess.Popen) -> None:
    """Windows: Prozess an ein Job-Objekt hängen, das ihn beendet, sobald Bob endet (auch bei Absturz)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        from ctypes import wintypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = wintypes.HANDLE
        k32.OpenProcess.restype = wintypes.HANDLE

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

        class BASIC(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                        ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                        ("SchedulingClass", wintypes.DWORD)]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        job = k32.CreateJobObjectW(None, None)
        info = EXTENDED()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))  # ExtendedLimitInformation
        handle = k32.OpenProcess(0x0001 | 0x0100, False, proc.pid)  # PROCESS_TERMINATE | PROCESS_SET_QUOTA
        k32.AssignProcessToJobObject(job, handle)
        k32.CloseHandle(handle)
        _JOBS.append(job)  # Handle offen halten: wird beim Ende von Bob geschlossen -> Prozess endet
    except Exception:  # noqa: BLE001 – ohne Job-Objekt läuft es trotzdem, nur ohne Absicherung
        log.warning("KI-Prozess konnte nicht an Bob gebunden werden", exc_info=True)


_JOBS: list = []


def server_exe() -> Path | None:
    exe = vendor_dir() / "llama" / "llama-server.exe"
    return exe if exe.exists() else None


def model_path() -> Path | None:
    d = vendor_dir() / "models"
    models = sorted(d.glob("*.gguf")) if d.is_dir() else []
    models = [m for m in models if not m.name.startswith("mmproj")]
    return models[0] if models else None


def available() -> bool:
    return server_exe() is not None and model_path() is not None


class LocalLLM:
    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._lock = threading.RLock()
        self._last_use = 0.0
        self._log_file = None

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def start(self) -> None:
        with self._lock:
            if self.running:
                return
            exe, model = server_exe(), model_path()
            if not exe or not model:
                raise LLMError("Lokale KI ist nicht installiert (vendor/llama, vendor/models)")
            s = config.load()
            args = [
                str(exe), "-m", str(model), "--host", "127.0.0.1", "--port", str(PORT),
                "-c", "8192", "-np", "1", "--no-webui", "--jinja",
                "-ngl", "99" if s.llm_gpu else "0",
                "-t", str(max(2, (os.cpu_count() or 4) // 2)),
            ]
            self._log_file = open(config.data_dir() / "llama.log", "ab")
            flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            log.info("Starte lokale KI: %s (GPU: %s)", model.name, s.llm_gpu)
            self._proc = subprocess.Popen(args, stdout=self._log_file, stderr=subprocess.STDOUT,
                                          stdin=subprocess.DEVNULL, creationflags=flags)
            _kill_with_parent(self._proc)
            deadline = time.time() + START_TIMEOUT
            while time.time() < deadline:
                if self._proc.poll() is not None:
                    raise LLMError(f"KI-Server ist beim Start abgestürzt (siehe {config.data_dir() / 'llama.log'})")
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=2) as r:
                        if r.status == 200:
                            self._last_use = time.time()
                            return
                except (urllib.error.URLError, OSError):
                    pass
                time.sleep(0.5)
            self.stop()
            raise LLMError("KI-Server startet nicht rechtzeitig")

    def stop(self) -> None:
        with self._lock:
            if self._proc is not None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
                self._proc = None
                log.info("Lokale KI beendet")
            if self._log_file:
                self._log_file.close()
                self._log_file = None

    def stop_if_idle(self) -> None:
        if self.running and time.time() - self._last_use > IDLE_SECONDS:
            self.stop()

    def chat_json(self, system: str, user: str, schema: dict, max_tokens: int = 200, timeout: float = 300) -> dict:
        """Antwort als JSON, per Schema erzwungen."""
        self.start()
        body = {
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": 0,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_schema", "json_schema": {"name": "antwort", "schema": schema, "strict": True}},
            "chat_template_kwargs": {"enable_thinking": False},
        }
        req = urllib.request.Request(
            f"http://127.0.0.1:{PORT}/v1/chat/completions", data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8"))
        except (urllib.error.URLError, OSError) as e:
            raise LLMError(f"KI-Anfrage fehlgeschlagen: {e}") from e
        finally:
            self._last_use = time.time()
        content = data["choices"][0]["message"].get("content") or ""
        try:
            return json.loads(content)
        except json.JSONDecodeError as e:
            raise LLMError(f"KI-Antwort ist kein JSON: {content[:200]}") from e


llm = LocalLLM()
