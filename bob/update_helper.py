"""Update-Helfer: tauscht Bobs Programmcode aus, während Bob beendet ist.

Läuft als eigener Prozess (von bob.updates.apply gestartet, aus einer Kopie im Datenordner) und
nutzt nur die Standardbibliothek, denn der Ordner bob/ wird währenddessen umbenannt.

  1. warten, bis das alte Bob beendet ist und der Port frei wird
  2. bob/ -> bob.old/, bob.new/ -> bob/
  3. Bob neu starten und warten, bis es mit der neuen Versionsnummer antwortet
  4. klappt das nicht: neue Fassung nach bob.failed/, bob.old/ zurück nach bob/, alte Fassung starten
Das Ergebnis landet in update_result.json; Bob zeigt es nach dem Start einmal an.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

LOG: Path | None = None


def log(msg: str) -> None:
    if LOG:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")


def wait_pid(pid: int, seconds: float) -> None:
    """Warten, bis der Prozess endet; hängt er, wird er beendet."""
    if os.name != "nt":
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                os.kill(pid, 0)
            except OSError:
                return
            time.sleep(0.3)
        return
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    h = k32.OpenProcess(0x00100000 | 0x0001, False, pid)  # SYNCHRONIZE | PROCESS_TERMINATE
    if not h:
        return  # schon beendet
    try:
        if k32.WaitForSingleObject(ctypes.c_void_p(h), int(seconds * 1000)) != 0:
            log(f"Bob (PID {pid}) beendet sich nicht, wird hart beendet")
            k32.TerminateProcess(ctypes.c_void_p(h), 1)
            k32.WaitForSingleObject(ctypes.c_void_p(h), 10_000)
    finally:
        k32.CloseHandle(ctypes.c_void_p(h))


def port_free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def wait_port_free(port: int, seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end and not port_free(port):
        time.sleep(0.3)


def rename(src: Path, dst: Path, seconds: float = 20) -> None:
    """Umbenennen mit Wiederholung: Virenscanner oder Explorer halten Dateien manchmal kurz fest."""
    end = time.monotonic() + seconds
    while True:
        try:
            src.rename(dst)
            return
        except OSError:
            if time.monotonic() > end:
                raise
            time.sleep(0.5)


def remove(path: Path) -> None:
    if not path.exists():
        return
    shutil.rmtree(path, ignore_errors=True)
    if path.exists():  # ließ sich nicht ganz löschen: beiseite stellen
        rename(path, path.with_name(f"{path.name}-{int(time.time())}"))


def start(cmd: list[str], cwd: Path) -> subprocess.Popen:
    flags = 0x08000000 | 0x00000200 if os.name == "nt" else 0  # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    log("Starte: " + " ".join(cmd))
    return subprocess.Popen(cmd, cwd=str(cwd), creationflags=flags,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def running_version(port: int) -> str | None:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=3) as r:
            return json.loads(r.read()).get("version")
    except (OSError, ValueError):
        return None


def wait_up(port: int, version: str, proc: subprocess.Popen, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if proc.poll() is not None:
            log(f"Neue Fassung hat sich beendet (Code {proc.returncode})")
            return False
        if running_version(port) == version:
            return True
        time.sleep(1)
    log("Neue Fassung antwortet nicht")
    return False


def main(argv: list[str] | None = None) -> int:
    global LOG
    ap = argparse.ArgumentParser()
    for name in ("--root", "--from", "--to", "--result", "--staged", "--log"):
        ap.add_argument(name, required=True)
    ap.add_argument("--pid", type=int, required=True)
    ap.add_argument("--port", type=int, required=True)
    ap.add_argument("--startup-seconds", type=float, default=120)
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    cmd = a.cmd[1:] if a.cmd[:1] == ["--"] else a.cmd
    LOG = Path(a.log)
    root = Path(a.root)
    bob, new, old, failed = (root / n for n in ("bob", "bob.new", "bob.old", "bob.failed"))
    result = {"ok": False, "from": getattr(a, "from"), "to": a.to, "at": time.strftime("%Y-%m-%dT%H:%M:%S")}

    def finish(ok: bool, error: str = "") -> int:
        result.update(ok=ok, error=error)
        Path(a.result).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        Path(a.staged).unlink(missing_ok=True)
        log(f"Ergebnis: {result}")
        return 0 if ok else 1

    log(f"Update {result['from']} -> {a.to}")
    wait_pid(a.pid, 30)
    wait_port_free(a.port, 20)

    try:
        remove(old)
        rename(bob, old)
        rename(new, bob)
    except OSError as e:
        log(f"Austausch fehlgeschlagen: {e!r}")
        if not bob.exists() and old.exists():
            rename(old, bob)
        start(cmd, root)
        return finish(False, "Die Programmdateien ließen sich nicht ersetzen. Die bisherige Version läuft weiter.")

    proc = start(cmd, root)
    if wait_up(a.port, a.to, proc, a.startup_seconds):
        return finish(True)

    # Zurück zur alten Fassung
    try:
        proc.kill()
        proc.wait(10)
    except (OSError, subprocess.TimeoutExpired):
        pass
    wait_port_free(a.port, 20)
    try:
        remove(failed)
        rename(bob, failed)
        rename(old, bob)
    except OSError as e:
        log(f"Zurückschalten fehlgeschlagen: {e!r}")
        return finish(False, "Die neue Version startet nicht, und die alte ließ sich nicht wiederherstellen. "
                             "Bitte das vollständige Setup erneut installieren.")
    start(cmd, root)
    return finish(False, "Die neue Version ist nicht gestartet. Bob hat die bisherige Version wiederhergestellt.")


if __name__ == "__main__":
    sys.exit(main())
