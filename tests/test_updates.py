import base64
import io
import json
import socket
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from bob import config, support, update_helper, updates
from bob.server import app
from tools.build_update import build_package, public_key_b64


@pytest.fixture
def key():
    private = Ed25519PrivateKey.generate()
    return private, public_key_b64(private)


def source(tmp_path: Path, version: str, main: str = "") -> Path:
    src = tmp_path / f"src-{version}" / "bob"
    (src / "static").mkdir(parents=True, exist_ok=True)
    (src / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    (src / "static" / "app.js").write_text("// neu\n", encoding="utf-8")
    if main:
        (src / "__main__.py").write_text(main, encoding="utf-8")
    (src / "__pycache__").mkdir(exist_ok=True)
    (src / "__pycache__" / "x.pyc").write_bytes(b"alt")
    return src


def package(tmp_path, private, version="0.8.0", **kw) -> bytes:
    data, _ = build_package(source(tmp_path, version), private, notes="Neu: Statistik", requires=[], **kw)
    return data


def rezip(data: bytes, change) -> bytes:
    """Update-Datei auspacken, verändern, wieder einpacken (Signatur bleibt die alte)."""
    files = {}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for n in z.namelist():
            files[n] = z.read(n)
    change(files)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, d in files.items():
            z.writestr(n, d)
    return buf.getvalue()


# --------------------------------------------------------------------------- Prüfen

def test_valid_package(tmp_path, key):
    private, pub = key
    m, _ = updates.read_package(package(tmp_path, private), pub)
    assert m["version"] == "0.8.0" and m["notes"] == "Neu: Statistik"
    assert set(m["files"]) == {"bob/__init__.py", "bob/static/app.js"}  # ohne __pycache__
    with zipfile.ZipFile(io.BytesIO(package(tmp_path, private))) as z:
        # keine Dateiendungen im Zip, sonst sperren Mailprogramme den Anhang
        assert all("." not in n.split("/")[-1] for n in z.namelist() if n.startswith("data/"))
        assert not any(n.endswith((".js", ".py")) for n in z.namelist())


def test_rejects_foreign_key_and_tampering(tmp_path, key):
    private, pub = key
    data = package(tmp_path, private)
    other = public_key_b64(Ed25519PrivateKey.generate())
    with pytest.raises(updates.UpdateError, match="nicht echt signiert"):
        updates.read_package(data, other)

    def swap_file(f):
        blob = next(n for n in f if n.startswith("data/"))
        f[blob] = b"// boese\n"
    with pytest.raises(updates.UpdateError, match="Prüfsumme"):
        updates.read_package(rezip(data, swap_file), pub)

    def add_file(f):
        f["bob/extra.py"] = b"print('x')"
    with pytest.raises(updates.UpdateError, match="passt nicht"):
        updates.read_package(rezip(data, add_file), pub)

    def edit_manifest(f):
        m = json.loads(f["manifest.json"])
        m["version"] = "9.9.9"
        f["manifest.json"] = json.dumps(m).encode()
    with pytest.raises(updates.UpdateError, match="nicht echt signiert"):
        updates.read_package(rezip(data, edit_manifest), pub)

    with pytest.raises(updates.UpdateError, match="keine Update-Datei"):
        updates.read_package(b"kein zip", pub)
    with pytest.raises(updates.UpdateError, match="keinen Update-Schlüssel"):
        updates.read_package(data, "")


def test_rejects_unsafe_paths(tmp_path, key):
    private, pub = key
    for bad in ("../evil.py", "bob/../../evil.py", "/bob/x.py", "bob\\x.py", "C:/bob/x.py", "other/x.py"):
        def change(f, bad=bad):
            m = json.loads(f["manifest.json"])
            m["files"][bad] = "0" * 64
            raw = json.dumps(m).encode()
            f["manifest.json"] = raw
            f["manifest.sig"] = base64.b64encode(private.sign(raw))  # korrekt signiert, trotzdem abgelehnt
        with pytest.raises(updates.UpdateError, match="ungültige Pfade"):
            updates.read_package(rezip(package(tmp_path, private), change), pub)


def test_compatibility():
    m = {"version": "0.8.0", "min_version": "0.7.0", "requires": ["pymupdf==2.2"]}
    ok = {"pymupdf": "2.2"}.get
    updates.check_compatible(m, "0.7.0", ok)
    with pytest.raises(updates.UpdateError, match="nicht neuer"):
        updates.check_compatible(m, "0.8.0", ok)
    with pytest.raises(updates.UpdateError, match="mindestens Version 0.7.0"):
        updates.check_compatible(m, "0.6.9", ok)
    with pytest.raises(updates.UpdateError, match=r"pymupdf 2.2 \(vorhanden: 2.1\)"):
        updates.check_compatible(m, "0.7.0", {"pymupdf": "2.1"}.get)
    assert updates.parse_version("0.10.0") > updates.parse_version("0.9.9")


# --------------------------------------------------------------------------- Bereitlegen

def test_stage_and_discard(tmp_path, key, folders):
    private, pub = key
    root = tmp_path / "app"
    (root / "bob").mkdir(parents=True)
    info = updates.stage(package(tmp_path, private), root, "0.7.0", lambda _: None, pub)
    assert info["version"] == "0.8.0"
    assert (root / "bob.new" / "static" / "app.js").read_text() == "// neu\n"
    assert updates.staged(root)["version"] == "0.8.0"
    updates.discard(root)
    assert not (root / "bob.new").exists() and updates.staged(root) is None


def test_dev_environment_refuses(tmp_path, key, folders):
    private, pub = key
    with pytest.raises(updates.UpdateError, match="Entwicklungsumgebung"):
        updates.stage(package(tmp_path, private), public_key=pub)
    r = TestClient(app).post("/api/update", content=package(tmp_path, private))
    assert r.status_code == 422


def test_status_and_support_bundle(folders):
    client = TestClient(app)
    s = client.get("/api/status").json()
    assert s["version"] and s["update"]["installed"] is False
    (config.data_dir() / "bob.log").write_text("Zeile 1\n", encoding="utf-8")
    r = client.get("/api/support")
    assert r.status_code == 200 and support.filename() in r.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert {"system.txt", "settings.yaml", "bob.log"} <= set(z.namelist())
        assert "bob.sqlite" not in z.namelist()


def test_result_is_shown_once(folders):
    (config.data_dir() / "update_result.json").write_text('{"ok": true, "to": "0.8.0"}', encoding="utf-8")
    updates.load_result()
    assert updates.last_result()["to"] == "0.8.0"
    assert not (config.data_dir() / "update_result.json").exists()
    updates.dismiss_result()
    assert updates.last_result() is None
    # Der Helfer schreibt das Ergebnis erst, wenn die neue Fassung schon läuft
    (config.data_dir() / "update_result.json").write_text('{"ok": true, "to": "0.8.1"}', encoding="utf-8")
    assert updates.status()["result"]["to"] == "0.8.1"


# --------------------------------------------------------------------------- Helfer (echter Prozessablauf)

FAKE_MAIN = """
import http.server, json, sys
from bob import __version__
port = int(sys.argv[sys.argv.index("--port") + 1])
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"version": __version__}).encode()
        self.send_response(200); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass
http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def run_helper(tmp_path, new_main: str) -> tuple[dict, subprocess.Popen | None, int]:
    root = tmp_path / "app"
    old = source(tmp_path, "0.7.0", FAKE_MAIN)
    new = source(tmp_path, "0.8.0", new_main)
    import shutil
    shutil.copytree(old, root / "bob")
    shutil.copytree(new, root / "bob.new")
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    port = free_port()
    result, staged = tmp_path / "result.json", tmp_path / "staged.json"
    staged.write_text("{}")
    code = update_helper.main([
        "--pid", str(gone.pid), "--root", str(root), "--port", str(port), "--from", "0.7.0", "--to", "0.8.0",
        "--result", str(result), "--staged", str(staged), "--log", str(tmp_path / "update.log"),
        "--startup-seconds", "20", "--", sys.executable, "-m", "bob", "--port", str(port)])
    assert not staged.exists()
    return json.loads(result.read_text(encoding="utf-8")) | {"code": code}, root, port


def stop_fake(port: int) -> str | None:
    v = update_helper.running_version(port)
    # Mini-Bob über seinen Port finden und beenden
    out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True).stdout
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].endswith(f":{port}") and parts[3] == "LISTENING":
            subprocess.run(["taskkill", "/F", "/PID", parts[4]], capture_output=True)
    return v


@pytest.mark.skipif(sys.platform != "win32", reason="Helfer ist für Windows gebaut")
def test_helper_swaps_and_starts_new_version(tmp_path):
    res, root, port = run_helper(tmp_path, FAKE_MAIN)
    try:
        assert res["ok"] and res["code"] == 0
        assert '"0.8.0"' in (root / "bob" / "__init__.py").read_text()
        assert '"0.7.0"' in (root / "bob.old" / "__init__.py").read_text()
        assert not (root / "bob.new").exists()
    finally:
        assert stop_fake(port) == "0.8.0"


@pytest.mark.skipif(sys.platform != "win32", reason="Helfer ist für Windows gebaut")
def test_helper_rolls_back_when_new_version_crashes(tmp_path):
    res, root, port = run_helper(tmp_path, "raise SystemExit('kaputt')\n")
    try:
        assert not res["ok"] and "bisherige Version wiederhergestellt" in res["error"]
        assert '"0.7.0"' in (root / "bob" / "__init__.py").read_text()
        assert '"0.8.0"' in (root / "bob.failed" / "__init__.py").read_text()
        for _ in range(40):  # alte Fassung wurde wieder gestartet
            if update_helper.running_version(port):
                break
            import time
            time.sleep(0.25)
    finally:
        assert stop_fake(port) == "0.7.0"
