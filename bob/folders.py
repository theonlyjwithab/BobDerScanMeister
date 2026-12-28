"""Ordnerauswahl in der Oberfläche: Schnellzugriff, Laufwerke und Unterordner auflisten, Ordner anlegen."""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

from bob import archive


class FolderError(Exception):
    pass


# Feste Kennungen von Windows. Darüber stimmen die Pfade auch, wenn z. B. OneDrive den Desktop umgeleitet hat.
_KNOWN = (
    ("Desktop", "desktop", "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}", "Desktop"),
    ("Dokumente", "documents", "{FDD39AD0-238F-46AF-ADB4-6C85480369C7}", "Documents"),
    ("Downloads", "downloads", "{374DE290-123F-4565-9164-39C4925E467B}", "Downloads"),
    ("Bilder", "pictures", "{33E28130-4E1E-4676-835A-98395C3BC3BB}", "Pictures"),
)
_DRIVE_TYPES = {2: "Wechseldatenträger", 3: "Lokaler Datenträger", 4: "Netzlaufwerk", 5: "CD/DVD"}
_HIDDEN = stat.FILE_ATTRIBUTE_HIDDEN | stat.FILE_ATTRIBUTE_SYSTEM


def _known_folder(guid: str) -> str | None:
    import ctypes
    import uuid
    fid = (ctypes.c_byte * 16).from_buffer_copy(uuid.UUID(guid).bytes_le)
    out = ctypes.c_void_p()
    try:
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(fid), 0, None, ctypes.byref(out)) != 0:
            return None
        return ctypes.wstring_at(out)
    finally:
        ctypes.windll.ole32.CoTaskMemFree(out)


def places() -> list[dict]:
    """Einstiegspunkte links im Fenster: persönliche Ordner und Laufwerke."""
    home = Path.home()
    found = [{"name": "Persönlicher Ordner", "path": str(home), "kind": "home"}]
    for name, kind, guid, fallback in _KNOWN:
        path = _known_folder(guid) if sys.platform == "win32" else str(home / fallback)
        if path and Path(path).is_dir():
            found.append({"name": name, "path": path, "kind": kind})
    if sys.platform != "win32":
        return [*found, {"name": "Dateisystem", "path": "/", "kind": "drive"}]
    import ctypes
    for drive in os.listdrives():
        # Nur den Typ abfragen, nicht das Laufwerk selbst: ein getrenntes Netzlaufwerk würde lange blockieren
        label = _DRIVE_TYPES.get(ctypes.windll.kernel32.GetDriveTypeW(drive), "Laufwerk")
        found.append({"name": f"{label} ({drive[:2]})", "path": drive, "kind": "drive"})
    return found


def _is_hidden(entry: os.DirEntry) -> bool:
    if entry.name.startswith("."):
        return True
    return bool(getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0) & _HIDDEN)


def _subfolders(folder: Path) -> list[dict]:
    found = []
    with os.scandir(folder) as entries:
        for e in entries:
            try:
                if e.is_dir() and not _is_hidden(e):
                    found.append({"name": e.name, "path": e.path})
            except OSError:
                continue  # einzelner Eintrag nicht lesbar: weglassen
    return found


def _absolute(path: str) -> Path:
    text = path.strip().strip('"')  # „Als Pfad kopieren“ im Explorer setzt Anführungszeichen
    if len(text) == 2 and text[1] == ":":
        text += os.sep  # „D:“ allein meint unter Windows den aktuellen Ordner auf D:
    p = Path(text)
    if not text or not p.is_absolute():
        raise FolderError("Bitte einen vollständigen Pfad angeben, z. B. D:\\Scans")
    return Path(os.path.normpath(p))


def browse(path: str) -> dict:
    folder = _absolute(path)
    try:
        children = _subfolders(folder)
    except (FileNotFoundError, NotADirectoryError) as e:
        raise FolderError(f"Ordner nicht gefunden: {folder}") from e
    except PermissionError as e:
        raise FolderError(f"Kein Zugriff auf diesen Ordner: {folder}") from e
    except OSError as e:
        raise FolderError(f"Ordner nicht erreichbar: {folder}") from e
    parent = str(folder.parent) if folder.parent != folder else None
    return {"path": str(folder), "parent": parent, "folders": children}


def browse_nearest(path: str) -> dict:
    """Start des Fensters: der eingetragene Ordner, sonst der nächste vorhandene darüber, sonst der persönliche."""
    try:
        folder = _absolute(path)
    except FolderError:
        return browse(str(Path.home()))
    for candidate in (folder, *folder.parents):
        try:
            return browse(str(candidate))
        except FolderError:
            continue
    return browse(str(Path.home()))


def create(parent: str, name: str) -> dict:
    clean = archive.clean_part(name)
    if not clean:
        raise FolderError("Bitte einen Namen für den neuen Ordner eingeben")
    target = _absolute(parent) / clean
    try:
        target.mkdir()
    except FileExistsError as e:
        raise FolderError(f"„{clean}“ gibt es hier schon") from e
    except OSError as e:
        raise FolderError(f"Ordner ließ sich nicht anlegen: {target}") from e
    return browse(str(target))
