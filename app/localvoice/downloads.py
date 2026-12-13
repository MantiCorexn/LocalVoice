"""Resumable, verified downloads for speech models and the NVIDIA GPU runtime.

- Progress, speed and time left are reported while downloading.
- Pause keeps the partial file; Resume continues from the same byte (HTTP Range).
  Partial downloads also survive quitting the app or a lost connection.
- Every file is checked before use: SHA-256 for the large files, the Git blob hash
  for small ones, both taken from the publisher's file listing.
- HTTPS only (redirects to plain HTTP are refused), only expected file names are
  accepted (no path tricks), and free disk space is checked before starting.
- Only one download runs at a time; others wait in a queue.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field, replace
from http.client import IncompleteRead
from pathlib import Path

from . import config

log = logging.getLogger(__name__)

USER_AGENT = f"LocalVoice/{config.APP_VERSION}"
HF = "https://huggingface.co"
CHUNK = 256 * 1024
_MODEL_FILE = re.compile(r"^(config\.json|preprocessor_config\.json|model\.bin|tokenizer\.json|vocabulary\.[A-Za-z0-9]{1,8})$")
_REQUIRED = {"config.json", "model.bin", "tokenizer.json"}
_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
MARKER = ".complete.json"
PARTIAL = ".download"

# Network retry policy for flaky connections (each retry resumes, nothing is lost).
RETRIES = 4


class DownloadError(Exception):
    pass


class _Stop(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason  # "pause" | "cancel"


@dataclass
class FileSpec:
    name: str
    url: str
    size: int
    sha256: str | None = None
    git_sha1: str | None = None


@dataclass
class Job:
    key: str  # "model:<name>" or "gpu"
    title: str
    state: str = "missing"  # missing|queued|running|verifying|paused|done|error
    done: int = 0
    total: int = 0
    speed: float = 0.0  # bytes/second
    error: str = ""
    installed_bytes: int = 0
    stop: str | None = field(default=None, repr=False)

    @property
    def eta(self) -> float | None:
        if self.speed <= 1 or self.total <= 0:
            return None
        return max(0.0, (self.total - self.done) / self.speed)


# --------------------------------------------------------------------------- HTTP
class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    allow_http = False

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not (self.allow_http or newurl.lower().startswith("https://")):
            raise DownloadError("Refused an insecure (non-HTTPS) redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener(allow_http=False):
    handler = _HttpsOnlyRedirect()
    handler.allow_http = allow_http
    ctx = ssl.create_default_context()  # certificate + hostname verification on
    return urllib.request.build_opener(handler, urllib.request.HTTPSHandler(context=ctx))


def _check_url(url, allow_http):
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme != "https" and not (allow_http and scheme == "http"):
        raise DownloadError("Refused a non-HTTPS address")


def get_json(url: str, allow_http=False, timeout=25, limit=4 * 1024 * 1024):
    _check_url(url, allow_http)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with _opener(allow_http).open(req, timeout=timeout) as resp:
        data = resp.read(limit + 1)
    if len(data) > limit:
        raise DownloadError("Unexpectedly large response")
    return json.loads(data.decode("utf-8"))


# ---------------------------------------------------------------------- manifests
def parse_model_tree(repo: str, revision: str, tree: list, base: str = HF) -> list[FileSpec]:
    if not _HEX40.match(revision or ""):
        raise DownloadError("Bad revision id from server")
    files = []
    for entry in tree:
        if not isinstance(entry, dict) or entry.get("type") != "file":
            continue
        path = entry.get("path", "")
        if not isinstance(path, str) or not _MODEL_FILE.match(path):
            continue  # only the files the model needs, and never a path with folders
        lfs = entry.get("lfs")
        if isinstance(lfs, dict):
            sha256, size = str(lfs.get("oid", "")), lfs.get("size")
            if not _HEX64.match(sha256):
                raise DownloadError(f"Missing checksum for {path}")
            spec = FileSpec(path, "", int(size), sha256=sha256)
        else:
            oid = str(entry.get("oid", ""))
            if not _HEX40.match(oid):
                raise DownloadError(f"Missing checksum for {path}")
            spec = FileSpec(path, "", int(entry.get("size")), git_sha1=oid)
        if spec.size < 0 or spec.size > 8 * 1024**3:
            raise DownloadError(f"Unexpected size for {path}")
        spec.url = f"{base}/{repo}/resolve/{revision}/{urllib.parse.quote(path)}"
        files.append(spec)
    names = {f.name for f in files}
    if not _REQUIRED <= names:
        raise DownloadError("The model listing is missing required files")
    return files


def model_manifest(name: str, base: str = HF, allow_http=False) -> tuple[str, list[FileSpec]]:
    repo = config.MODEL_REPOS[name]
    info = get_json(f"{base}/api/models/{repo}", allow_http)
    revision = str(info.get("sha", ""))
    tree = get_json(f"{base}/api/models/{repo}/tree/{revision}", allow_http)
    if not isinstance(tree, list):
        raise DownloadError("Unexpected model listing")
    return revision, parse_model_tree(repo, revision, tree, base)


def gpu_manifest() -> list[FileSpec]:
    g = config.GPU_RUNTIME
    return [FileSpec("runtime.whl", g["url"], g["size"], sha256=g["sha256"])]


# ----------------------------------------------------------------------- hashing
def file_matches(path: Path, spec: FileSpec, stop_reason=lambda: None) -> bool:
    if path.stat().st_size != spec.size:
        return False
    if spec.sha256:
        h = hashlib.sha256()
        expected = spec.sha256
    else:
        h = hashlib.sha1()
        h.update(b"blob %d\0" % spec.size)  # Git's blob hash
        expected = spec.git_sha1
    with open(path, "rb") as fh:
        while True:
            reason = stop_reason()
            if reason:
                raise _Stop(reason)
            block = fh.read(4 * 1024 * 1024)
            if not block:
                break
            h.update(block)
    return h.hexdigest() == expected


# ---------------------------------------------------------------------- on disk
def human(n: float) -> str:
    if n >= 1024**3:
        return f"{n / 1024**3:.2f} GB"
    if n >= 1024**2:
        return f"{n / 1024**2:.0f} MB"
    if n >= 1024:
        return f"{n / 1024:.0f} KB"
    return f"{int(n)} B"


_human = human


def dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def model_is_installed(model_dir: Path) -> bool:
    return (model_dir / MARKER).is_file() and all((model_dir / f).is_file() for f in _REQUIRED)


def migrate_legacy_model(model_dir: Path) -> bool:
    """Convert a model downloaded by LocalVoice 1.0 (Hugging Face cache layout).

    Complete models are moved into the new flat layout; abandoned partial
    downloads are deleted to free the space. Returns True if a model is usable.
    """
    if model_is_installed(model_dir):
        return True
    legacy = [p for p in model_dir.glob("models--*") if p.is_dir()]
    if not legacy:
        return False
    snapshot = None
    for snap in sorted(legacy[0].glob("snapshots/*")):
        if all((snap / f).exists() for f in _REQUIRED):
            snapshot = snap
    if snapshot is not None:
        for item in snapshot.iterdir():
            if _MODEL_FILE.match(item.name):
                src = Path(os.path.realpath(item))
                shutil.move(str(src), str(model_dir / item.name))
        (model_dir / MARKER).write_text(json.dumps({"legacy": True}), encoding="utf-8")
        log.info("Migrated legacy model %s", model_dir.name)
    for p in legacy:
        shutil.rmtree(p, ignore_errors=True)
    shutil.rmtree(model_dir / ".cache", ignore_errors=True)
    return model_is_installed(model_dir)


def gpu_is_installed(gdir: Path) -> bool:
    return (gdir / MARKER).is_file() and all(
        (gdir / Path(m).name).is_file() for m in config.GPU_RUNTIME["members"])


# ------------------------------------------------------------------- the manager
class DownloadManager:
    """Thread-safe. Callbacks fire on worker threads: marshal to the UI yourself."""

    def __init__(self, storage_root_fn, on_update=None, on_finished=None, allow_http=False,
                 hf_base=HF):
        self._root = storage_root_fn
        self._on_update = on_update or (lambda job: None)
        self._on_finished = on_finished or (lambda job: None)
        self._allow_http = allow_http
        self._hf = hf_base
        self._lock = threading.RLock()
        self._jobs: dict[str, Job] = {}
        self._queue: list[str] = []
        self._worker: threading.Thread | None = None
        self.gpu_manifest_fn = gpu_manifest
        self.refresh()

    # ---- paths
    def models_root(self) -> Path:
        p = Path(self._root()) / "models"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def gpu_root(self) -> Path:
        return Path(self._root()) / "gpu"

    def target_dir(self, key: str) -> Path:
        if key == "gpu":
            return self.gpu_root()
        return self.models_root() / key.split(":", 1)[1]

    # ---- state
    @staticmethod
    def title_for(key: str) -> str:
        if key == "gpu":
            return config.GPU_RUNTIME["title"]
        return key.split(":", 1)[1]

    def keys(self) -> list[str]:
        return [f"model:{n}" for n in config.MODEL_REPOS] + ["gpu"]

    def refresh(self) -> None:
        """Re-read what is on disk (after start-up or a storage change)."""
        with self._lock:
            for key in self.keys():
                job = self._jobs.get(key)
                if job and job.state in ("running", "queued", "verifying"):
                    continue
                self._jobs[key] = self._scan(key)

    def _scan(self, key: str) -> Job:
        job = Job(key, self.title_for(key))
        d = self.target_dir(key)
        try:
            if key == "gpu":
                installed = gpu_is_installed(d)
                job.total = config.GPU_RUNTIME["size"]
            else:
                installed = migrate_legacy_model(d) if d.exists() else False
        except OSError:
            log.exception("Scanning %s failed", key)
            installed = False
        if installed:
            job.state = "done"
            job.installed_bytes = dir_size(d) - (dir_size(d / PARTIAL) if (d / PARTIAL).exists() else 0)
            job.done = job.total = job.installed_bytes
        elif (d / PARTIAL).is_dir():
            job.state = "paused"
            meta = self._read_meta(d / PARTIAL)
            if meta:
                job.total = sum(f["size"] for f in meta.get("files", []))
                job.done = sum(min((d / PARTIAL / (f["name"] + ".part")).stat().st_size, f["size"])
                               for f in meta.get("files", []) if (d / PARTIAL / (f["name"] + ".part")).exists())
        return job

    @staticmethod
    def _read_meta(pdir: Path):
        try:
            return json.loads((pdir / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def job(self, key: str) -> Job:
        with self._lock:
            return replace(self._jobs[key])

    def installed_models(self) -> set[str]:
        with self._lock:
            return {k.split(":", 1)[1] for k, j in self._jobs.items() if k.startswith("model:") and j.state == "done"}

    def gpu_installed(self) -> bool:
        with self._lock:
            return self._jobs["gpu"].state == "done"

    def busy(self) -> bool:
        with self._lock:
            return any(j.state in ("running", "queued", "verifying") for j in self._jobs.values())

    def _emit(self, job: Job):
        try:
            self._on_update(replace(job))
        except Exception:
            log.exception("update callback failed")

    # ---- commands
    def start(self, key: str) -> None:
        with self._lock:
            job = self._jobs[key]
            if job.state in ("running", "queued", "verifying", "done"):
                return
            job.state, job.error, job.stop = "queued", "", None
            self._queue.append(key)
            self._emit(job)
            self._kick()

    def pause(self, key: str) -> None:
        with self._lock:
            job = self._jobs[key]
            if job.state == "queued":
                self._queue.remove(key)
                job.state = "paused" if (self.target_dir(key) / PARTIAL).exists() else "missing"
                self._emit(job)
            elif job.state in ("running", "verifying"):
                job.stop = "pause"

    def cancel(self, key: str) -> None:
        with self._lock:
            job = self._jobs[key]
            if job.state == "queued":
                self._queue.remove(key)
            if job.state in ("running", "verifying"):
                job.stop = "cancel"  # the worker deletes the partial files
                return
            shutil.rmtree(self.target_dir(key) / PARTIAL, ignore_errors=True)
            self._jobs[key] = self._scan(key)
            self._emit(self._jobs[key])

    def delete(self, key: str) -> None:
        """Remove an installed model / GPU runtime from disk."""
        with self._lock:
            if self._jobs[key].state in ("running", "queued", "verifying"):
                return
            d = self.target_dir(key)
            if key == "gpu":
                for m in config.GPU_RUNTIME["members"]:
                    try:
                        (d / Path(m).name).unlink()
                    except FileNotFoundError:
                        pass
                for extra in (MARKER, PARTIAL):
                    p = d / extra
                    shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)
            else:
                shutil.rmtree(d, ignore_errors=True)
            self._jobs[key] = self._scan(key)
            self._emit(self._jobs[key])

    def pause_all(self) -> None:
        with self._lock:
            for key in list(self._queue):
                self.pause(key)
            for key, j in self._jobs.items():
                if j.state in ("running", "verifying"):
                    j.stop = "pause"

    def wait_idle(self, timeout=30.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            w = self._worker
            if w is None or not w.is_alive():
                return True
            time.sleep(0.05)
        return False

    # ---- worker
    def _kick(self):
        if self._worker and self._worker.is_alive():
            return
        self._worker = threading.Thread(target=self._loop, name="downloads", daemon=True)
        self._worker.start()

    def _loop(self):
        while True:
            with self._lock:
                if not self._queue:
                    self._worker = None
                    return
                key = self._queue.pop(0)
                job = self._jobs[key]
                job.state, job.speed = "running", 0.0
                self._emit(job)
            self._run(job)
            self._on_finished(replace(job))

    def _run(self, job: Job):
        key = job.key
        dest = self.target_dir(key)
        pdir = dest / PARTIAL
        try:
            pdir.mkdir(parents=True, exist_ok=True)
            files, revision = self._load_or_fetch_manifest(key, pdir)
            job.total = sum(f.size for f in files)
            job.done = sum(min((pdir / (f.name + ".part")).stat().st_size, f.size)
                           for f in files if (pdir / (f.name + ".part")).exists())
            self._check_space(dest, job, key)
            self._emit(job)

            for spec in files:
                self._fetch_with_retries(job, spec, pdir / (spec.name + ".part"))

            job.state, job.speed = "verifying", 0.0
            self._emit(job)
            for spec in files:
                part = pdir / (spec.name + ".part")
                if not file_matches(part, spec, lambda: job.stop):
                    part.unlink(missing_ok=True)
                    raise DownloadError(f"{spec.name} failed its checksum and was discarded. Press Retry.")

            if key == "gpu":
                self._install_gpu(pdir, dest)
            else:
                self._install_model(pdir, dest, files, revision)
            shutil.rmtree(pdir, ignore_errors=True)
            with self._lock:
                fresh = self._scan(key)
                job.state, job.installed_bytes = fresh.state, fresh.installed_bytes
                job.done = job.total = fresh.installed_bytes
            log.info("Download %s finished", key)
        except _Stop as stop:
            if stop.reason == "cancel":
                shutil.rmtree(pdir, ignore_errors=True)
                with self._lock:
                    fresh = self._scan(key)
                    job.state, job.done, job.total = fresh.state, fresh.done, fresh.total
            else:
                job.state = "paused"
            job.speed = 0.0
        except Exception as exc:
            job.state, job.speed = "error", 0.0
            job.error = _friendly(exc)
            log.warning("Download %s failed: %s", key, type(exc).__name__)
        finally:
            job.stop = None
            with self._lock:
                self._jobs[key] = job
            self._emit(job)

    def _load_or_fetch_manifest(self, key, pdir: Path):
        meta = self._read_meta(pdir)
        if meta and meta.get("key") == key:
            files = [FileSpec(**f) for f in meta["files"]]
            for f in files:  # never trust a stored file name blindly
                if key != "gpu" and not _MODEL_FILE.match(f.name):
                    raise DownloadError("Corrupted download state. Press Cancel, then Download again.")
                _check_url(f.url, self._allow_http)
            return files, meta.get("revision", "")
        if key == "gpu":
            files, revision = self.gpu_manifest_fn(), config.GPU_RUNTIME["version"]
        else:
            revision, files = model_manifest(key.split(":", 1)[1], self._hf, self._allow_http)
        for leftover in pdir.glob("*.part"):  # parts from an older revision
            leftover.unlink(missing_ok=True)
        (pdir / "manifest.json").write_text(json.dumps(
            {"key": key, "revision": revision, "files": [f.__dict__ for f in files]}), encoding="utf-8")
        return files, revision

    def _check_space(self, dest: Path, job: Job, key: str):
        need = job.total - job.done
        if key == "gpu":
            need += config.GPU_RUNTIME["installed_size"]
        need = int(need * 1.05) + 50 * 1024 * 1024
        free = shutil.disk_usage(dest).free
        if free < need:
            drive = os.path.splitdrive(str(dest))[0] or str(dest)
            raise DownloadError(f"Not enough free space on {drive} (needs {_human(need)}, has {_human(free)}). "
                                "Free some space or change the download folder.")

    def _fetch_with_retries(self, job: Job, spec: FileSpec, part: Path):
        attempt = 0
        while True:
            try:
                self._fetch(job, spec, part)
                return
            except (urllib.error.URLError, TimeoutError, ConnectionError, IncompleteRead, OSError) as exc:
                if isinstance(exc, urllib.error.HTTPError) and exc.code in (401, 403, 404, 410):
                    raise
                if isinstance(exc, (PermissionError, FileNotFoundError)) or getattr(exc, "errno", None) == 28:
                    raise  # disk problems: retrying won't help
                attempt += 1
                if attempt > RETRIES:
                    raise
                log.info("Network hiccup (%s), retry %d", type(exc).__name__, attempt)
                for _ in range(int(2 ** attempt * 10)):  # back off, but stay pausable
                    if job.stop:
                        raise _Stop(job.stop)
                    time.sleep(0.1)

    def _fetch(self, job: Job, spec: FileSpec, part: Path):
        have = part.stat().st_size if part.exists() else 0
        if have > spec.size:
            part.unlink()
            job.done -= spec.size
            have = 0
        if have == spec.size:
            return
        _check_url(spec.url, self._allow_http)
        headers = {"User-Agent": USER_AGENT}
        if have:
            headers["Range"] = f"bytes={have}-"
        req = urllib.request.Request(spec.url, headers=headers)
        with _opener(self._allow_http).open(req, timeout=20) as resp:
            mode = "ab"
            if have and resp.status != 206:  # server ignored Range: start this file over
                job.done -= have
                have, mode = 0, "wb"
            elif have:
                rng = resp.headers.get("Content-Range", "")
                m = re.match(r"bytes (\d+)-", rng)
                if not m or int(m.group(1)) != have:
                    part.unlink()  # can't trust this partial file: start it over
                    job.done -= have
                    raise ConnectionError("unexpected byte range")
            window_start, window_bytes, last_emit = time.monotonic(), 0, 0.0
            with open(part, mode) as fh:
                while True:
                    if job.stop:
                        raise _Stop(job.stop)
                    chunk = resp.read(CHUNK)
                    if not chunk:
                        break
                    if have + len(chunk) > spec.size:
                        raise DownloadError("Server sent more data than expected")
                    fh.write(chunk)
                    have += len(chunk)
                    job.done += len(chunk)
                    window_bytes += len(chunk)
                    now = time.monotonic()
                    if now - window_start >= 0.5:
                        rate = window_bytes / (now - window_start)
                        job.speed = rate if job.speed == 0 else job.speed * 0.7 + rate * 0.3
                        window_start, window_bytes = now, 0
                    if now - last_emit >= 0.2:
                        last_emit = now
                        self._emit(job)
        if have != spec.size:
            raise IncompleteRead(b"", spec.size - have)

    def _install_model(self, pdir: Path, dest: Path, files, revision):
        for spec in files:
            os.replace(pdir / (spec.name + ".part"), dest / spec.name)
        (dest / MARKER).write_text(json.dumps({
            "repo": config.MODEL_REPOS[dest.name], "revision": revision,
            "files": {f.name: f.size for f in files}}), encoding="utf-8")

    def _install_gpu(self, pdir: Path, dest: Path):
        wheel = pdir / "runtime.whl.part"
        wanted = set(config.GPU_RUNTIME["members"])
        with zipfile.ZipFile(wheel) as z:
            names = set(z.namelist())
            if not wanted <= names:
                raise DownloadError("GPU package is missing expected files")
            for member in config.GPU_RUNTIME["members"]:  # exact names only: no path traversal
                out = dest / (Path(member).name + ".tmp")
                with z.open(member) as src, open(out, "wb") as dst:
                    shutil.copyfileobj(src, dst, 4 * 1024 * 1024)
        for member in config.GPU_RUNTIME["members"]:
            name = Path(member).name
            os.replace(dest / (name + ".tmp"), dest / name)
        (dest / MARKER).write_text(json.dumps({"version": config.GPU_RUNTIME["version"],
                                               "sha256": config.GPU_RUNTIME["sha256"]}), encoding="utf-8")


def _friendly(exc: Exception) -> str:
    if isinstance(exc, DownloadError):
        return str(exc)
    if isinstance(exc, urllib.error.HTTPError):
        return f"The server refused the download (HTTP {exc.code}). Try again later."
    if isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError, IncompleteRead)):
        return "Connection lost. Press Retry to continue from where it stopped."
    if isinstance(exc, PermissionError):
        return "No permission to write to the download folder. Choose another folder."
    if isinstance(exc, OSError):
        return f"Disk error: {exc.strerror or type(exc).__name__}"
    return "Unexpected error. See app.log."


# --------------------------------------------------------------- moving storage
def move_storage(old_root: Path, new_root: Path, progress=None) -> None:
    """Move models/ and gpu/ from old_root to new_root (copy, verify size, delete)."""
    progress = progress or (lambda done, total: None)
    pairs = []
    for sub in ("models", "gpu"):
        src, dst = old_root / sub, new_root / sub
        if not src.exists():
            continue
        try:
            if os.path.realpath(src) == os.path.realpath(dst) or (dst.exists() and os.path.samefile(src, dst)):
                continue  # already the same physical folder (e.g. a junction)
        except OSError:
            pass
        pairs.append((src, dst))
    total = sum(dir_size(s) for s, _ in pairs)
    done = 0
    copied: list[Path] = []
    try:
        for src, dst in pairs:
            for root, _dirs, files in os.walk(src):
                rel = Path(root).relative_to(src)
                (dst / rel).mkdir(parents=True, exist_ok=True)
                for name in files:
                    s, d = Path(root) / name, dst / rel / name
                    if d.exists():
                        raise DownloadError(f"{d} already exists in the new folder")
                    with open(s, "rb") as fi, open(d, "wb") as fo:
                        copied.append(d)
                        while True:
                            block = fi.read(8 * 1024 * 1024)
                            if not block:
                                break
                            fo.write(block)
                            done += len(block)
                            progress(done, total)
                    if d.stat().st_size != s.stat().st_size:
                        raise DownloadError(f"Copy of {name} is incomplete")
    except Exception:
        for d in copied:  # roll back: the old folder is untouched
            try:
                d.unlink()
            except OSError:
                pass
        raise
    for src, _ in pairs:
        if _is_junction(src) or os.path.islink(src):
            real = os.path.realpath(src)
            shutil.rmtree(real, ignore_errors=True)  # the folder the link pointed to
            os.rmdir(src) if _is_junction(src) else os.unlink(src)
        else:
            shutil.rmtree(src, ignore_errors=True)


def _is_junction(p: Path) -> bool:
    fn = getattr(os.path, "isjunction", None)
    return bool(fn and fn(p))
