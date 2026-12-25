"""Bob von innen beenden (für Updates): __main__ trägt ein, wie das in der jeweiligen Startart geht."""
from __future__ import annotations

import os
import threading
from typing import Callable

argv: list[str] = []          # Startargumente ohne Programmnamen, für den Neustart nach einem Update
_exit: Callable[[], None] | None = None

EXIT_DEADLINE = 25            # Sekunden; danach wird hart beendet


def set_exit(fn: Callable[[], None]) -> None:
    global _exit
    _exit = fn


def request_exit() -> None:
    """Sauber beenden (eigener Thread, damit eine laufende Anfrage noch antworten kann).
    Hängt das Beenden, endet der Prozess nach EXIT_DEADLINE trotzdem."""
    def run():
        if _exit:
            _exit()
        else:
            os._exit(0)
    t = threading.Timer(1.0, run)
    t.daemon = True
    t.start()
    hard = threading.Timer(EXIT_DEADLINE, lambda: os._exit(0))
    hard.daemon = True
    hard.start()
