"""Speech-to-text with faster-whisper (OpenAI Whisper, CTranslate2 build).

Models are loaded only from folders on disk that the download manager has
verified. This module never touches the network.
CTranslate2 model files are plain weights + JSON (no pickle), so a model file
can't execute code when loaded.
"""
from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from . import config, gpu, textproc

os.environ.setdefault("HF_HUB_OFFLINE", "1")  # belt and braces: no hub access from here
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
os.environ.setdefault("DO_NOT_TRACK", "1")

log = logging.getLogger(__name__)


@dataclass
class Result:
    text: str
    speech_seconds: float
    language: str


class Engine:
    """Thread-safe: one model in memory; loading and transcribing are serialized."""

    def __init__(self):
        self._lock = threading.Lock()
        self._model = None
        self.loaded: tuple[str, str] | None = None  # (model name, "cpu"|"gpu")

    @staticmethod
    def _threads() -> int:
        cores = os.cpu_count() or 4
        return max(2, min(8, cores // 2 if cores >= 8 else cores))

    def unload(self) -> None:
        with self._lock:
            self._model, self.loaded = None, None

    def load(self, name: str, model_dir: Path, device: str, gpu_dir: Path | None = None) -> None:
        with self._lock:
            if self.loaded == (name, device) and self._model is not None:
                return
            from faster_whisper import WhisperModel

            self._model, self.loaded = None, None
            if device == "gpu":
                gpu.prepare(gpu_dir)
                model = WhisperModel(str(model_dir), device="cuda", compute_type=gpu.COMPUTE_TYPE)
            else:
                model = WhisperModel(str(model_dir), device="cpu", compute_type="int8",
                                     cpu_threads=self._threads())
            try:  # warm-up so the first real dictation isn't slow
                warm = (np.random.default_rng(0).standard_normal(8000) * 0.01).astype(np.float32)
                segs, _ = model.transcribe(warm, language="en" if name in config.ENGLISH_ONLY else None,
                                           beam_size=1, without_timestamps=True)
                for _ in segs:
                    pass
            except Exception:
                log.warning("Warm-up failed (non-fatal)")
            self._model, self.loaded = model, (name, device)
            log.info("Model %s ready on %s", name, device)

    @property
    def ready(self) -> bool:
        return self._model is not None

    def transcribe(self, audio: np.ndarray, settings: config.Settings) -> Result:
        with self._lock:
            model = self._model
            if model is None:
                raise RuntimeError("No speech model loaded")
            name = self.loaded[0]
            language = settings.language
            if name in config.ENGLISH_ONLY:
                language = "en"  # an English-only model can't do anything else
            prompt = textproc.build_prompt(settings.vocabulary, language)
            segments, info = model.transcribe(
                audio,
                language=None if language == "auto" else language,
                beam_size=1 if settings.quality == "fast" else 5,
                initial_prompt=prompt,
                # Gentle speech detection: keep natural pauses (Whisper uses them to
                # place full stops) and pad words so soft starts/ends aren't clipped.
                vad_filter=True,
                vad_parameters={"threshold": 0.4, "min_silence_duration_ms": 2000, "speech_pad_ms": 500},
                condition_on_previous_text=False,
                without_timestamps=True,
            )
            # Whisper already drops segments it judges to be silence (no_speech_threshold).
            parts = [seg.text.strip() for seg in segments]
        text = " ".join(p for p in parts if p)
        text = textproc.strip_prompt_echo(text, prompt)
        speech = float(getattr(info, "duration_after_vad", None) or info.duration)
        if textproc.is_hallucination(text, speech):
            text = ""
        return Result(text=text, speech_seconds=speech, language=info.language)


def pick_model(settings: config.Settings, installed: set[str]) -> tuple[str | None, str]:
    """Best installed model for the current settings, plus a note if it's a stand-in."""
    wanted = config.model_name(settings.quality, settings.language)
    if wanted in installed:
        return wanted, ""
    order_en = ["small.en", "distil-large-v3.5", "base.en", "large-v3-turbo", "small", "base"]
    order_multi = ["large-v3-turbo", "small", "base"]
    order = order_en if settings.language == "en" else order_multi
    for name in order:
        if name in installed:
            label = config.MODELS[settings.quality][3]
            return name, f"Using {name} until the {label} model is downloaded"
    return None, "No speech model downloaded yet"
