"""Einstellungen und Speicherorte.

Programmdaten (Datenbank, Vorschaubilder, Einstellungen) liegen in
%LOCALAPPDATA%\\BobDerScanmeister, mit BOB_DATA_DIR überschreibbar (z. B. für Tests).
"""
from __future__ import annotations

import os
import threading
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

import yaml

DEFAULT_CATEGORIES = [
    "Finanzen",
    "Wohnen",
    "Gesundheit",
    "Behörden",
    "Arbeit",
    "Fahrzeug",
    "Einkäufe",
    "Sonstiges",
]


def data_dir() -> Path:
    env = os.environ.get("BOB_DATA_DIR")
    if env:
        base = Path(env)
    else:
        base = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "BobDerScanmeister"
    base.mkdir(parents=True, exist_ok=True)
    return base


@dataclass
class Settings:
    inbox_dir: str = ""
    archive_dir: str = ""
    port: int = 8765
    # Anteil dunkler Pixel im Innenbereich, unter dem eine Seite als leer gilt.
    blank_ink_ratio: float = 0.003
    # Rand (Anteil der Seitenbreite/-höhe), der bei der Leerseiten-Erkennung ignoriert
    # wird: Lochungen, Schatten an den Kanten, Randstempel.
    blank_margin: float = 0.08
    categories: list[str] = field(default_factory=lambda: list(DEFAULT_CATEGORIES))
    # None = Originale nie automatisch löschen.
    delete_originals_after_days: int | None = None
    # Lokale KI (llama.cpp) für Felder, die die Regeln nicht sicher erkennen, und unsichere Trennstellen
    llm_enabled: bool = True
    # Integrierte Grafik (Vulkan) mitnutzen; aus = nur CPU
    llm_gpu: bool = True

    @property
    def configured(self) -> bool:
        return bool(self.inbox_dir and self.archive_dir)


_lock = threading.Lock()
_cached: Settings | None = None


def settings_path() -> Path:
    return data_dir() / "settings.yaml"


def load() -> Settings:
    global _cached
    with _lock:
        if _cached is not None:
            return _cached
        path = settings_path()
        s = Settings()
        if path.exists():
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            known = {f.name for f in fields(Settings)}
            s = Settings(**{k: v for k, v in raw.items() if k in known})
        _cached = s
        return s


def save(s: Settings) -> None:
    global _cached
    with _lock:
        path = settings_path()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(yaml.safe_dump(asdict(s), allow_unicode=True, sort_keys=False), encoding="utf-8")
        os.replace(tmp, path)
        _cached = s


def reset_cache() -> None:
    global _cached
    with _lock:
        _cached = None
