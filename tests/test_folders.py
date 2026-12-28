from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bob.server import app


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "Scans"
    for name in ("b-Ordner", "Ärzte & Co", "A-Ordner", ".versteckt"):
        (root / name).mkdir(parents=True)
    (root / "datei.pdf").write_bytes(b"x")
    return root


def test_lists_only_visible_folders(client, tree):
    r = client.get("/api/folders", params={"path": str(tree)}).json()
    assert {f["name"] for f in r["folders"]} == {"A-Ordner", "b-Ordner", "Ärzte & Co"}
    assert r["path"] == str(tree)
    assert r["parent"] == str(tree.parent)


def test_path_copied_from_explorer_with_quotes(client, tree):
    assert client.get("/api/folders", params={"path": f'"{tree}"'}).json()["path"] == str(tree)


def test_root_has_no_parent(client, tree):
    assert client.get("/api/folders", params={"path": tree.anchor}).json()["parent"] is None


@pytest.mark.parametrize("path", ["", "Scans", "{tree}/fehlt", "{tree}/datei.pdf"])
def test_unusable_path_is_reported(client, tree, path):
    r = client.get("/api/folders", params={"path": path.format(tree=tree)})
    assert r.status_code == 422
    assert isinstance(r.json()["detail"], str)


def test_start_falls_back_to_nearest_existing_folder(client, tree):
    def start(path):
        return client.get("/api/folders", params={"path": path, "nearest": True}).json()["path"]
    assert start(str(tree / "weg" / "ganz weg")) == str(tree)
    assert start("") == str(Path.home())


def test_create_folder_opens_it(client, tree):
    r = client.post("/api/folders", json={"parent": str(tree), "name": "Neu: 2026"})
    assert r.json()["path"] == str(tree / "Neu 2026")
    assert (tree / "Neu 2026").is_dir()
    for name in ("Neu 2026", "  ", ".."):  # schon da, leer, kein Ausbruch nach oben
        assert client.post("/api/folders", json={"parent": str(tree), "name": name}).status_code == 422


def test_places_exist(client):
    places = client.get("/api/folders/places").json()
    assert places[0]["path"] == str(Path.home())
    assert any(p["kind"] == "drive" for p in places)
