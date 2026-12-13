"""Settings: defaults, strict validation, atomic save.

Everything is stored per-user in %LOCALAPPDATA%\\LocalVoice. The settings file is
treated as untrusted input: every field is type- and range-checked, and anything
unexpected falls back to the default, so a corrupted or tampered file cannot
make the app load an arbitrary model path or crash it.
"""
from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

APP_NAME = "LocalVoice"
APP_VERSION = "1.2.1"

log = logging.getLogger(__name__)

# Win32 hotkey modifier flags (RegisterHotKey).
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_MASK = MOD_ALT | MOD_CONTROL | MOD_SHIFT | MOD_WIN

VK_SPACE = 0x20
# Virtual keys that are modifiers themselves and so can't be the main hotkey key.
_MODIFIER_VKS = {0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5}
# Keys that must never be the main hotkey (would break normal typing or the system).
_FORBIDDEN_VKS = _MODIFIER_VKS | {0x1B}  # 0x1B = Esc, reserved for "cancel"

# quality -> (english-only model, multilingual model, download size, label)
MODELS: dict[str, tuple[str, str, str, str]] = {
    "fast": ("base.en", "base", "~145 MB", "Fast"),
    "balanced": ("small.en", "small", "~480 MB", "Balanced"),
    # Full Whisper (turbo) for both languages: the compressed English-only distil model
    # punctuated long dictations poorly, so it is no longer the default.
    "accurate": ("large-v3-turbo", "large-v3-turbo", "~1.5 GB", "Accurate"),
}

# Where each model is published (same repos faster-whisper itself uses).
MODEL_REPOS: dict[str, str] = {
    "base.en": "Systran/faster-whisper-base.en",
    "base": "Systran/faster-whisper-base",
    "small.en": "Systran/faster-whisper-small.en",
    "small": "Systran/faster-whisper-small",
    "distil-large-v3.5": "distil-whisper/distil-large-v3.5-ct2",
    "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
}
ENGLISH_ONLY = {"base.en", "small.en", "distil-large-v3.5"}

# NVIDIA cuBLAS for CUDA 12: the only GPU library CTranslate2 needs. Pinned to an
# exact file on PyPI and verified by SHA-256 before anything is extracted from it.
GPU_RUNTIME = {
    "title": "NVIDIA GPU support (cuBLAS 12.9)",
    "url": "https://files.pythonhosted.org/packages/20/e2/fc9a0e985249d873150276d5afb02e39a66817fedbf1a385724393e505ed/"
           "nvidia_cublas_cu12-12.9.2.10-py3-none-win_amd64.whl",
    "size": 553162896,
    "sha256": "623f43027d40d44ceadf0043f002bd25cf353e8f13ce90b9a87057019f560661",
    "members": ["nvidia/cublas/bin/cublasLt64_12.dll", "nvidia/cublas/bin/cublas64_12.dll"],
    "installed_size": 771191808,
    "version": "12.9.2.10",
}
LANGUAGES: dict[str, str] = {"en": "English", "bn": "Bangla", "auto": "Auto-detect"}

MAX_VOCAB_CHARS = 600
MAX_LABEL_CHARS = 40
MAX_DEVICE_CHARS = 200
MAX_PATH_CHARS = 200
DEVICES = ("cpu", "gpu")


def data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    path = Path(base) / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_storage() -> Path:
    return data_dir()


def storage_root(settings: "Settings | None" = None) -> Path:
    """Folder that holds the big downloads: models/ and gpu/."""
    if settings is not None and settings.storage_dir:
        return Path(settings.storage_dir)
    return default_storage()


def models_dir(settings: "Settings | None" = None) -> Path:
    path = storage_root(settings) / "models"
    path.mkdir(parents=True, exist_ok=True)
    return path


def gpu_dir(settings: "Settings | None" = None) -> Path:
    return storage_root(settings) / "gpu"


def is_valid_storage_dir(value: str) -> bool:
    return (
        isinstance(value, str)
        and 3 <= len(value) <= MAX_PATH_CHARS
        and value.isprintable()
        and os.path.isabs(value)
        and not value.startswith("\\\\")  # no network shares (slow, and not ours)
    )


def model_name(quality: str, language: str) -> str:
    english, multi, _, _ = MODELS[quality]
    return english if language == "en" else multi


def hotkey_label(vk: int, mods: int, key_name: str) -> str:
    parts = []
    if mods & MOD_CONTROL:
        parts.append("Ctrl")
    if mods & MOD_ALT:
        parts.append("Alt")
    if mods & MOD_SHIFT:
        parts.append("Shift")
    if mods & MOD_WIN:
        parts.append("Win")
    parts.append(key_name)
    return " + ".join(parts)


def is_valid_hotkey(vk: int, mods: int) -> bool:
    return (
        isinstance(vk, int)
        and isinstance(mods, int)
        and 0x01 <= vk <= 0xFE
        and vk not in _FORBIDDEN_VKS
        and (mods & ~MOD_MASK) == 0
        and (mods & (MOD_CONTROL | MOD_ALT | MOD_WIN)) != 0  # Shift alone would eat capitals
    )


_LABEL_OK = re.compile(r"^[\w +\-.,;'/\\\[\]`=]{1,%d}$" % MAX_LABEL_CHARS)


@dataclass
class Settings:
    hotkey_vk: int = VK_SPACE
    hotkey_mods: int = MOD_CONTROL | MOD_ALT
    hotkey_label: str = "Ctrl + Alt + Space"
    language: str = "en"
    quality: str = "balanced"
    microphone: str = ""  # empty = Windows default input device
    vocabulary: str = ""
    remove_fillers: bool = True
    trailing_space: bool = True
    sounds: bool = True
    autostart: bool = False
    first_run: bool = True
    device: str = "cpu"  # "cpu" or "gpu" (NVIDIA)
    storage_dir: str = ""  # empty = %LOCALAPPDATA%\\LocalVoice
    extra: dict = field(default_factory=dict, repr=False)  # never persisted

    # ---- validation -------------------------------------------------------
    @classmethod
    def from_dict(cls, raw: object) -> "Settings":
        s = cls()
        if not isinstance(raw, dict):
            return s
        defaults = asdict(s)

        def take(name, kind):
            value = raw.get(name, defaults[name])
            # bool is a subclass of int; keep them apart.
            if kind is int and isinstance(value, bool):
                return defaults[name]
            return value if isinstance(value, kind) else defaults[name]

        # The three hotkey fields are accepted together or not at all, so the
        # label shown can never disagree with the keys actually registered.
        vk, mods, label = raw.get("hotkey_vk"), raw.get("hotkey_mods"), raw.get("hotkey_label")
        if (type(vk) is int and type(mods) is int and isinstance(label, str)
                and is_valid_hotkey(vk, mods) and _LABEL_OK.match(label)):
            s.hotkey_vk, s.hotkey_mods, s.hotkey_label = vk, mods, label

        lang = take("language", str)
        s.language = lang if lang in LANGUAGES else s.language
        quality = take("quality", str)
        s.quality = quality if quality in MODELS else s.quality

        mic = take("microphone", str)
        s.microphone = mic if len(mic) <= MAX_DEVICE_CHARS and mic.isprintable() else ""
        s.vocabulary = clean_vocabulary(take("vocabulary", str))

        device = take("device", str)
        s.device = device if device in DEVICES else s.device
        storage = take("storage_dir", str)
        s.storage_dir = storage if (storage == "" or is_valid_storage_dir(storage)) else ""

        for name in ("remove_fillers", "trailing_space", "sounds", "autostart", "first_run"):
            setattr(s, name, take(name, bool))
        return s

    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("extra", None)
        return d


def clean_vocabulary(text: str) -> str:
    """Keep printable characters only, collapse whitespace, cap the length."""
    text = "".join(ch if ch.isprintable() else " " for ch in text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:MAX_VOCAB_CHARS]


class SettingsStore:
    def __init__(self, path: Path | None = None):
        self.path = path or (data_dir() / "settings.json")

    def load(self) -> Settings:
        try:
            if self.path.stat().st_size > 64 * 1024:  # absurdly large: not ours
                raise ValueError("settings file too large")
            with open(self.path, "r", encoding="utf-8") as fh:
                return Settings.from_dict(json.load(fh))
        except FileNotFoundError:
            return Settings()
        except Exception as exc:  # corrupted: keep a copy for inspection, use defaults
            log.warning("Settings unreadable (%s); using defaults", type(exc).__name__)
            try:
                os.replace(self.path, self.path.with_suffix(".broken.json"))
            except OSError:
                pass
            return Settings()

    def save(self, settings: Settings) -> None:
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(settings.to_dict(), fh, indent=2)
        os.replace(tmp, self.path)  # atomic on NTFS: never a half-written file
