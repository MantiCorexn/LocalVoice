import hashlib
import json
import os
import re
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

from localvoice import config, downloads  # noqa: E402

REV = "a" * 40
MODEL = "small.en"
REPO = config.MODEL_REPOS[MODEL]


def git_sha1(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class FakeHub:
    """Serves the Hugging Face API + files, with HTTP Range support."""

    def __init__(self):
        self.files = {
            "config.json": b'{"a": 1}',
            "tokenizer.json": b'{"tok": true}' * 50,
            "vocabulary.txt": b"hello\nworld\n",
            "model.bin": os.urandom(3 * 1024 * 1024 + 123),
            "../evil.bin": b"x",
            "README.md": b"readme",
        }
        self.corrupt = set()
        self.ignore_range = False
        self.delay = 0.0
        self.range_requests = 0
        hub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _json(self, obj):
                body = json.dumps(obj).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == f"/api/models/{REPO}":
                    return self._json({"sha": REV})
                if self.path == f"/api/models/{REPO}/tree/{REV}":
                    tree = []
                    for name, data in hub.files.items():
                        e = {"type": "file", "path": name, "size": len(data), "oid": git_sha1(data)}
                        if name == "model.bin":
                            e["lfs"] = {"oid": hashlib.sha256(data).hexdigest(), "size": len(data), "pointerSize": 134}
                        tree.append(e)
                    tree.append({"type": "directory", "path": "sub", "oid": "b" * 40, "size": 0})
                    return self._json(tree)
                m = re.match(rf"^/{re.escape(REPO)}/resolve/{REV}/(.+)$", self.path)
                if m:
                    name = m.group(1)
                    data = hub.files[name]
                    if name in hub.corrupt:
                        data = data[:-1] + bytes([data[-1] ^ 0xFF])
                    start = 0
                    rng = self.headers.get("Range")
                    if rng and not hub.ignore_range:
                        hub.range_requests += 1
                        start = int(re.match(r"bytes=(\d+)-", rng).group(1))
                        self.send_response(206)
                        self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                    else:
                        self.send_response(200)
                    body = data[start:]
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    try:
                        for i in range(0, len(body), 64 * 1024):
                            self.wfile.write(body[i:i + 64 * 1024])
                            if hub.delay:
                                time.sleep(hub.delay)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    return
                self.send_response(404)
                self.end_headers()

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


@pytest.fixture
def hub():
    h = FakeHub()
    yield h
    h.close()


def make_mgr(tmp_path, hub, updates=None):
    return downloads.DownloadManager(lambda: tmp_path, on_update=(updates.append if updates is not None else None),
                                     allow_http=True, hf_base=hub.base)


def wait_state(mgr, key, states, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        if mgr.job(key).state in states:
            return mgr.job(key)
        time.sleep(0.02)
    raise AssertionError(f"timeout, state={mgr.job(key).state} err={mgr.job(key).error}")


def test_full_download_verified_and_installed(tmp_path, hub):
    updates = []
    mgr = make_mgr(tmp_path, hub, updates)
    key = f"model:{MODEL}"
    assert mgr.job(key).state == "missing"
    mgr.start(key)
    job = wait_state(mgr, key, {"done", "error"})
    assert job.state == "done", job.error
    d = tmp_path / "models" / MODEL
    assert (d / "model.bin").read_bytes() == hub.files["model.bin"]
    assert not (d / "README.md").exists() and not (tmp_path / "models" / "evil.bin").exists()
    assert not list(tmp_path.rglob("evil.bin"))
    assert not (d / downloads.PARTIAL).exists()
    assert downloads.model_is_installed(d)
    assert MODEL in mgr.installed_models()
    assert any(u.state == "running" for u in updates)


def test_pause_then_resume_uses_range(tmp_path, hub):
    hub.delay = 0.01
    mgr = make_mgr(tmp_path, hub)
    key = f"model:{MODEL}"
    mgr.start(key)
    end = time.time() + 10
    while mgr.job(key).done < 600_000 and time.time() < end:
        time.sleep(0.01)
    mgr.pause(key)
    job = wait_state(mgr, key, {"paused"})
    assert 0 < job.done < job.total
    # A fresh manager (like restarting the app) sees the paused download.
    mgr2 = make_mgr(tmp_path, hub)
    assert mgr2.job(key).state == "paused" and mgr2.job(key).done > 0
    hub.delay = 0
    mgr2.start(key)
    job = wait_state(mgr2, key, {"done", "error"})
    assert job.state == "done", job.error
    assert hub.range_requests >= 1
    assert (tmp_path / "models" / MODEL / "model.bin").read_bytes() == hub.files["model.bin"]


def test_cancel_removes_partial(tmp_path, hub):
    hub.delay = 0.01
    mgr = make_mgr(tmp_path, hub)
    key = f"model:{MODEL}"
    mgr.start(key)
    while mgr.job(key).done < 200_000:
        time.sleep(0.01)
    mgr.cancel(key)
    job = wait_state(mgr, key, {"missing"})
    assert job.done == 0
    assert not (tmp_path / "models" / MODEL / downloads.PARTIAL).exists()


def test_corrupted_file_is_rejected(tmp_path, hub):
    hub.corrupt.add("model.bin")
    mgr = make_mgr(tmp_path, hub)
    key = f"model:{MODEL}"
    mgr.start(key)
    job = wait_state(mgr, key, {"done", "error"})
    assert job.state == "error" and "checksum" in job.error
    assert not (tmp_path / "models" / MODEL / "model.bin").exists()
    hub.corrupt.clear()
    mgr.start(key)  # Retry
    assert wait_state(mgr, key, {"done", "error"}).state == "done"


def test_server_ignoring_range_still_produces_correct_file(tmp_path, hub):
    hub.delay = 0.01
    mgr = make_mgr(tmp_path, hub)
    key = f"model:{MODEL}"
    mgr.start(key)
    while mgr.job(key).done < 400_000:
        time.sleep(0.01)
    mgr.pause(key)
    wait_state(mgr, key, {"paused"})
    hub.ignore_range, hub.delay = True, 0
    mgr.start(key)
    job = wait_state(mgr, key, {"done", "error"})
    assert job.state == "done", job.error
    assert (tmp_path / "models" / MODEL / "model.bin").read_bytes() == hub.files["model.bin"]


def test_not_enough_space(tmp_path, hub, monkeypatch):
    monkeypatch.setattr(downloads.shutil, "disk_usage", lambda p: type("U", (), {"free": 1000})())
    mgr = make_mgr(tmp_path, hub)
    key = f"model:{MODEL}"
    mgr.start(key)
    job = wait_state(mgr, key, {"error", "done"})
    assert job.state == "error" and "Not enough free space" in job.error


def test_https_required_by_default():
    with pytest.raises(downloads.DownloadError):
        downloads._check_url("http://example.com/x", allow_http=False)
    with pytest.raises(downloads.DownloadError):
        downloads._check_url("file:///etc/passwd", allow_http=False)
    downloads._check_url("https://huggingface.co/x", allow_http=False)


def test_manifest_parsing_matches_real_hf_format():
    # Shape copied from the live API response for Systran/faster-whisper-small.en.
    tree = [
        {"type": "file", "oid": "c7d9f3332a950355d5a77d85000f05e6f45435ea", "size": 1477, "path": ".gitattributes"},
        {"type": "file", "oid": "ced3fd5bbb3e9f7664658065d2d36164712cf1d5", "size": 2657, "path": "config.json"},
        {"type": "file", "oid": "8ebf0973579cfb13f4536b674d0ba3c6aecbc169", "size": 483545366,
         "lfs": {"oid": "62b2a45b05ee59acb4a5341b33ee35e041395d378d418a18acfe4c9e768ee37a", "size": 483545366,
                 "pointerSize": 134}, "xetHash": "e69f", "path": "model.bin"},
        {"type": "file", "oid": "15d7bdf9ba25718ca2504eec6a8f02bc55af0a6a", "size": 2128466, "path": "tokenizer.json"},
        {"type": "file", "oid": "ee695b8d3e3c10d488304e04468efec4ca27554a", "size": 422309, "path": "vocabulary.txt"},
    ]
    files = downloads.parse_model_tree("Systran/faster-whisper-small.en", "d" * 40, tree)
    names = {f.name: f for f in files}
    assert set(names) == {"config.json", "model.bin", "tokenizer.json", "vocabulary.txt"}
    assert names["model.bin"].sha256.startswith("62b2a45b") and names["model.bin"].size == 483545366
    assert names["config.json"].git_sha1 == "ced3fd5bbb3e9f7664658065d2d36164712cf1d5"
    assert names["model.bin"].url.startswith("https://huggingface.co/Systran/faster-whisper-small.en/resolve/dddd")


def test_legacy_hf_cache_layout_is_migrated(tmp_path):
    d = tmp_path / "models" / "small.en"
    snap = d / "models--Systran--faster-whisper-small.en" / "snapshots" / ("c" * 40)
    snap.mkdir(parents=True)
    for n in ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt"):
        (snap / n).write_bytes(n.encode())
    partial = tmp_path / "models" / "large-v3-turbo" / "models--x" / "blobs"
    partial.mkdir(parents=True)
    (partial / "abc.incomplete").write_bytes(b"0" * 1000)
    mgr = downloads.DownloadManager(lambda: tmp_path)
    assert mgr.installed_models() == {"small.en"}
    assert (d / "model.bin").read_bytes() == b"model.bin"
    assert not (d / "models--Systran--faster-whisper-small.en").exists()
    assert not (tmp_path / "models" / "large-v3-turbo" / "models--x").exists()  # space reclaimed


def test_gpu_runtime_install_extracts_only_expected_dlls(tmp_path, monkeypatch, hub):
    wheel = tmp_path / "w.whl"
    with zipfile.ZipFile(wheel, "w") as z:
        z.writestr("nvidia/cublas/bin/cublasLt64_12.dll", b"LT" * 1000)
        z.writestr("nvidia/cublas/bin/cublas64_12.dll", b"BL" * 1000)
        z.writestr("nvidia/cublas/bin/nvblas64_12.dll", b"NV")
        z.writestr("../../evil.dll", b"EVIL")
    data = wheel.read_bytes()
    hub.files["runtime.whl"] = data
    storage = tmp_path / "store"
    mgr = make_mgr(storage, hub)
    mgr.gpu_manifest_fn = lambda: [downloads.FileSpec(
        "runtime.whl", f"{hub.base}/{REPO}/resolve/{REV}/runtime.whl", len(data),
        sha256=hashlib.sha256(data).hexdigest())]
    monkeypatch.setitem(config.GPU_RUNTIME, "installed_size", 10)
    mgr.start("gpu")
    job = wait_state(mgr, "gpu", {"done", "error"})
    assert job.state == "done", job.error
    g = storage / "gpu"
    assert sorted(p.name for p in g.iterdir() if p.is_file()) == [".complete.json", "cublas64_12.dll", "cublasLt64_12.dll"]
    assert not list(tmp_path.rglob("evil.dll"))
    assert mgr.gpu_installed()
    mgr.delete("gpu")
    assert not mgr.gpu_installed() and not (g / "cublas64_12.dll").exists()


def test_move_storage(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    (old / "models" / "small.en").mkdir(parents=True)
    (old / "models" / "small.en" / "model.bin").write_bytes(b"x" * 5000)
    (old / "gpu").mkdir()
    (old / "gpu" / "cublas64_12.dll").write_bytes(b"y" * 100)
    seen = []
    downloads.move_storage(old, new, lambda d, t: seen.append((d, t)))
    assert (new / "models" / "small.en" / "model.bin").read_bytes() == b"x" * 5000
    assert (new / "gpu" / "cublas64_12.dll").exists()
    assert not (old / "models").exists() and not (old / "gpu").exists()
    assert seen[-1][0] == seen[-1][1] == 5100


def test_move_storage_same_physical_folder_is_noop(tmp_path):
    real = tmp_path / "D" / "models"
    real.mkdir(parents=True)
    (real / "f").write_bytes(b"1")
    old = tmp_path / "C"
    old.mkdir()
    os.symlink(real, old / "models")  # stands in for the Windows junction
    downloads.move_storage(old, tmp_path / "D")
    assert (real / "f").exists()


def test_settings_storage_and_device_validation(tmp_path):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"device": "tpu", "storage_dir": "relative\\path"}))
    s = config.SettingsStore(p).load()
    assert s.device == "cpu" and s.storage_dir == ""
    p.write_text(json.dumps({"device": "gpu", "storage_dir": str(tmp_path)}))
    s = config.SettingsStore(p).load()
    assert s.device == "gpu" and s.storage_dir == str(tmp_path)


def test_model_repos_match_faster_whisper():
    from faster_whisper.utils import _MODELS
    for name, repo in config.MODEL_REPOS.items():
        assert _MODELS[name] == repo
