"""Start: python -m bob  (startet den lokalen Server und öffnet den Browser).

Mit --tray (so startet die Verknüpfung des Installers, ohne Konsolenfenster über pythonw):
Symbol im Infobereich der Taskleiste mit "Öffnen" und "Beenden".
Läuft Bob schon, öffnet ein weiterer Start nur den Browser.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import threading
import time
import urllib.request
import webbrowser
from logging.handlers import RotatingFileHandler

import uvicorn

from bob import config, lifecycle

log = logging.getLogger("bob")


def message_box(text: str, title: str = "BobDerScanmeister") -> None:
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x10 | 0x40000)  # Fehler-Symbol, vorne
    else:
        print(text, file=sys.stderr)


def running_bob(port: int) -> bool | None:
    """True: Bob läuft schon. None: Port ist von etwas anderem belegt. False: frei."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=2) as r:
            return "configured" in json.loads(r.read())
    except (OSError, ValueError):
        pass
    import socket
    with socket.socket() as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return None
    return False


def setup_logging() -> None:
    handler = RotatingFileHandler(config.data_dir() / "bob.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    handlers: list[logging.Handler] = [handler]
    if sys.stderr is not None:  # unter pythonw gibt es keine Konsole
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=handlers)


def make_server(port: int) -> uvicorn.Server:
    # Nur an 127.0.0.1 binden: vertrauliche Dokumente, kein Zugriff aus dem Netzwerk
    cfg = uvicorn.Config("bob.server:app", host="127.0.0.1", port=port, log_level="warning", log_config=None)
    return uvicorn.Server(cfg)


def wait_until_up(port: int, seconds: float = 30) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if running_bob(port):
            return True
        time.sleep(0.3)
    return False


def run_tray(server: uvicorn.Server, url: str, open_browser: bool) -> None:
    import pystray

    from bob import icon

    thread = threading.Thread(target=server.run, name="server", daemon=True)
    thread.start()

    def on_open(_icon=None, _item=None):
        webbrowser.open(url)

    def on_quit(tray, _item=None):
        server.should_exit = True
        thread.join(timeout=30)
        tray.stop()

    tray = pystray.Icon(
        "BobDerScanmeister", icon.make(64), "BobDerScanmeister",
        menu=pystray.Menu(
            pystray.MenuItem("Öffnen", on_open, default=True),
            pystray.MenuItem("Beenden", on_quit),
        ),
    )
    lifecycle.set_exit(lambda: on_quit(tray))

    def after_start(tray_icon):
        tray_icon.visible = True
        if not wait_until_up(server.config.port):
            if thread.is_alive():
                return
            message_box("Bob konnte nicht starten. Details stehen in der Datei bob.log im Datenordner:\n"
                        f"{config.data_dir()}")
            tray_icon.stop()
            return
        if open_browser:
            on_open()

    tray.run(setup=after_start)


def main() -> None:
    parser = argparse.ArgumentParser(prog="bob", description="BobDerScanmeister")
    parser.add_argument("--port", type=int, help="Port (Standard aus den Einstellungen)")
    parser.add_argument("--no-browser", action="store_true", help="Browser nicht öffnen")
    parser.add_argument("--tray", action="store_true", help="mit Symbol in der Taskleiste, ohne Konsole")
    args = parser.parse_args()

    setup_logging()
    lifecycle.argv = sys.argv[1:]
    port = args.port or config.load().port
    url = f"http://127.0.0.1:{port}/"

    state = running_bob(port)
    if state:
        if not args.no_browser:
            webbrowser.open(url)
        return
    if state is None:
        message_box(f"Port {port} ist schon von einem anderen Programm belegt.\n"
                    "Bitte das andere Programm beenden und Bob neu starten.")
        sys.exit(1)

    server = make_server(port)
    lifecycle.set_exit(lambda: setattr(server, "should_exit", True))
    from bob import __version__
    log.info("BobDerScanmeister %s startet auf %s", __version__, url)
    if args.tray:
        try:
            run_tray(server, url, not args.no_browser)
        except Exception:
            log.exception("Absturz")
            message_box(f"Bob ist abgestürzt. Details stehen in bob.log im Datenordner:\n{config.data_dir()}")
            raise
        return

    if not args.no_browser:
        threading.Thread(target=lambda: wait_until_up(port) and webbrowser.open(url), daemon=True).start()
    print(f"BobDerScanmeister läuft auf {url}  (Beenden: Strg+C)")
    server.run()


if __name__ == "__main__":
    main()
