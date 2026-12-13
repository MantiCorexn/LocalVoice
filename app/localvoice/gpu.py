"""NVIDIA GPU support: detection, loading the CUDA library, and a crash-safe self-test.

Why a self-test in a separate process: if a GPU library is missing or the
driver is too old, CUDA can terminate the whole process instead of raising a
Python error. Testing in a short-lived child process means the worst case is
"GPU test failed, using CPU", never a crashed LocalVoice.
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

from . import config

log = logging.getLogger(__name__)
IS_WINDOWS = sys.platform == "win32"
COMPUTE_TYPE = "int8_float16"  # fast and light on VRAM (fits 4-6 GB laptop GPUs)


class GpuError(RuntimeError):
    pass


def detect() -> dict | None:
    """Name, memory and driver of the first NVIDIA GPU, via the driver's own nvcuda.dll."""
    if not IS_WINDOWS:
        return None
    try:
        cuda = ctypes.WinDLL("nvcuda.dll")
    except OSError:
        return None  # no NVIDIA driver installed
    try:
        if cuda.cuInit(0) != 0:
            return None
        count = ctypes.c_int(0)
        if cuda.cuDeviceGetCount(ctypes.byref(count)) != 0 or count.value < 1:
            return None
        dev = ctypes.c_int(0)
        cuda.cuDeviceGet(ctypes.byref(dev), 0)
        name = ctypes.create_string_buffer(256)
        cuda.cuDeviceGetName(name, 256, dev)
        mem = ctypes.c_size_t(0)
        cuda.cuDeviceTotalMem_v2(ctypes.byref(mem), dev)
        drv = ctypes.c_int(0)
        cuda.cuDriverGetVersion(ctypes.byref(drv))
        return {
            "name": name.value.decode(errors="replace").strip(),
            "vram_gb": round(mem.value / 1024**3, 1),
            "cuda": f"{drv.value // 1000}.{(drv.value % 1000) // 10}",
            "cuda_major": drv.value // 1000,
        }
    except Exception:
        log.exception("GPU detection failed")
        return None


def prepare(gdir: Path) -> None:
    """Make CTranslate2 find cuBLAS in our own folder (never from random PATH folders first)."""
    if not IS_WINDOWS:
        raise GpuError("GPU mode is only available on Windows")
    lt, blas = gdir / "cublasLt64_12.dll", gdir / "cublas64_12.dll"
    if not (lt.is_file() and blas.is_file()):
        raise GpuError("GPU support files are not downloaded")
    os.add_dll_directory(str(gdir))
    os.environ["PATH"] = str(gdir) + os.pathsep + os.environ.get("PATH", "")
    try:
        # Load by full path; CTranslate2's later LoadLibrary("cublas64_12.dll") reuses these.
        ctypes.WinDLL(str(lt))
        ctypes.WinDLL(str(blas))
    except OSError as exc:
        raise GpuError(f"Couldn't load the GPU library ({exc.winerror if hasattr(exc, 'winerror') else exc})") from exc


# --------------------------------------------------------------------- self-test
_CACHE = "gpu_test.json"


def _cache_path() -> Path:
    return config.data_dir() / _CACHE


def cached_ok(model_dir: Path, info: dict | None) -> bool:
    try:
        data = json.loads(_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return data.get(model_dir.name) == _fingerprint(info)


def _remember(model_dir: Path, info: dict | None) -> None:
    try:
        try:
            data = json.loads(_cache_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        data[model_dir.name] = _fingerprint(info)
        _cache_path().write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass


def forget() -> None:
    try:
        _cache_path().unlink()
    except OSError:
        pass


def _fingerprint(info):
    return f"{(info or {}).get('name')}|{(info or {}).get('cuda')}|{config.GPU_RUNTIME['version']}|{config.APP_VERSION}"


def _python_for_child() -> str:
    exe = sys.executable
    if exe.lower().endswith("pythonw.exe"):  # use the console build so we get its output
        alt = exe[:-len("pythonw.exe")] + "python.exe"
        if os.path.exists(alt):
            return alt
    return exe


def selftest(gdir: Path, model_dir: Path, info: dict | None, timeout: float = 180) -> tuple[bool, str]:
    """Load the model on the GPU in a child process and transcribe a test clip."""
    if cached_ok(model_dir, info):
        return True, "GPU verified"
    app_dir = str(Path(__file__).resolve().parent.parent)
    code = ("import sys; sys.path.insert(0, sys.argv[1]); "
            "from localvoice.gpu import _child_main; _child_main(sys.argv[2], sys.argv[3])")
    flags = 0x08000000 if IS_WINDOWS else 0  # CREATE_NO_WINDOW: no console flash
    try:
        proc = subprocess.run(
            [_python_for_child(), "-I", "-c", code, app_dir, str(gdir), str(model_dir)],
            capture_output=True, text=True, timeout=timeout, creationflags=flags,
        )
    except subprocess.TimeoutExpired:
        return False, "GPU test took too long"
    except OSError as exc:
        return False, f"GPU test couldn't start ({exc})"
    last = (proc.stdout or "").strip().splitlines()[-1:] or [""]
    try:
        result = json.loads(last[0])
    except ValueError:
        result = None
    if proc.returncode == 0 and result and result.get("ok"):
        _remember(model_dir, info)
        return True, "GPU verified"
    if result and result.get("error"):
        return False, result["error"]
    tail = " ".join((proc.stderr or "").strip().splitlines()[-2:])[:160]
    log.warning("GPU self-test failed (exit %s): %s", proc.returncode, tail)
    return False, "GPU test crashed. Updating the NVIDIA driver usually fixes this."


def _child_main(gdir: str, model_dir: str) -> None:
    def out(**kw):
        print(json.dumps(kw), flush=True)

    try:
        prepare(Path(gdir))
        import ctranslate2

        if ctranslate2.get_cuda_device_count() < 1:
            out(ok=False, error="No usable NVIDIA GPU (the driver may be too old: update it)")
            sys.exit(1)
        import numpy as np
        from faster_whisper import WhisperModel

        model = WhisperModel(model_dir, device="cuda", compute_type=COMPUTE_TYPE)
        clip = (np.random.default_rng(0).standard_normal(16000) * 0.01).astype(np.float32)
        segs, _ = model.transcribe(clip, beam_size=1, without_timestamps=True)
        list(segs)
        out(ok=True)
    except GpuError as exc:
        out(ok=False, error=str(exc))
        sys.exit(1)
    except Exception as exc:
        msg = str(exc).splitlines()[0][:140] if str(exc) else type(exc).__name__
        if "out of memory" in msg.lower():
            msg = "Not enough GPU memory for this model. Close games/apps or use a smaller model."
        out(ok=False, error=f"GPU error: {msg}")
        sys.exit(1)
