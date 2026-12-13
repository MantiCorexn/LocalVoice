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
                segs, _ = model.transcribe(warm, language="en",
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
        from faster_whisper.vad import VadOptions, get_speech_timestamps

        with self._lock:
            model = self._model
            if model is None:
                raise RuntimeError("No speech model loaded")
            name = self.loaded[0]
            prompt = textproc.build_prompt(settings.vocabulary)

            # Split at natural pauses into pieces Whisper can handle in ONE window.
            # Each piece gets the punctuation prompt, and no word is cut at a
            # 30-second window edge (both happen with one long transcribe call).
            speech = get_speech_timestamps(audio, VadOptions(
                threshold=0.4, min_silence_duration_ms=400, speech_pad_ms=0,
                max_speech_duration_s=CHUNK_SECONDS - 1))
            chunks = plan_chunks(speech, len(audio))
            texts, stats = [], []
            for start, stop in chunks:
                # Lead-in = custom words + punctuation style + the end of the previous
                # piece, so each piece continues in the same sentence style.
                context = textproc.tail_words(texts[-1], 30) if texts else ""
                piece_prompt = " ".join(p for p in (prompt, context) if p)
                segments, _info = model.transcribe(
                    audio[start:stop],
                    language="en",
                    beam_size=1 if settings.quality == "fast" else 5,
                    initial_prompt=piece_prompt,
                    vad_filter=False,  # already speech-only pieces
                    condition_on_previous_text=True,  # within one piece (max 25 s): safe
                    without_timestamps=False,  # Whisper's standard mode: segments end at sentence breaks
                )
                piece = join_segments(model, list(segments))
                piece = textproc.strip_prompt_echo(piece, piece_prompt)
                if piece:
                    texts.append(piece)
                stats.append(f"{(stop - start) / SAMPLE_RATE:.1f}s/{len(piece.split())}w/"
                             f"{sum(piece.count(c) for c in '.,?!;:')}p")
            # Counts only, never the words themselves.
            log.info("Transcribed %d piece(s) with %s: %s", len(chunks), name, " ".join(stats))
        text = " ".join(texts)
        speech_seconds = sum(s["end"] - s["start"] for s in speech) / 16000
        if textproc.is_hallucination(text, speech_seconds):
            text = ""
        return Result(text=text, speech_seconds=speech_seconds, language="en")


def join_segments(model, segments) -> str:
    """Decode a piece's tokens all at once.

    A character outside plain English (an accented name like "José", an emoji) can be
    several tokens, and Whisper's segment boundaries can fall inside one; decoding
    segments separately then yields "�". Decoding the whole piece together keeps it intact.
    """
    tok = getattr(model, "hf_tokenizer", None)
    tokens = [t for seg in segments for t in (getattr(seg, "tokens", None) or [])]
    if tok is not None and tokens:
        eot = tok.token_to_id("<|endoftext|>")
        if eot is not None:
            return tok.decode([t for t in tokens if t < eot]).replace("\ufffd", "").strip()
    return " ".join(seg.text.strip() for seg in segments).replace("\ufffd", "").strip()


CHUNK_SECONDS = 25
SAMPLE_RATE = 16000


def plan_chunks(speech: list[dict], total: int, max_s: float = CHUNK_SECONDS,
                pad_s: float = 0.3) -> list[tuple[int, int]]:
    """Group speech regions (sample offsets) into pieces of at most max_s seconds.

    Pieces start and end in pauses, keep the natural pauses inside them (Whisper
    uses those to place full stops), and never overlap.
    """
    max_len, pad = int(max_s * SAMPLE_RATE), int(pad_s * SAMPLE_RATE)
    chunks: list[list[int]] = []
    for seg in speech:
        s, e = max(0, seg["start"] - pad), min(total, seg["end"] + pad)
        if chunks and e - chunks[-1][0] <= max_len:
            chunks[-1][1] = max(chunks[-1][1], e)
        else:
            if chunks:
                s = max(s, chunks[-1][1])  # no overlap: never transcribe a sound twice
            chunks.append([s, e])
    out: list[tuple[int, int]] = []
    for s, e in chunks:  # safety net: VAD already caps continuous speech
        while e - s > max_len:
            out.append((s, s + max_len))
            s += max_len
        if e > s:
            out.append((s, e))
    return out


def pick_model(settings: config.Settings, installed: set[str]) -> tuple[str | None, str]:
    """Best installed model for the chosen accuracy, plus a note if it's a stand-in."""
    wanted = config.model_name(settings.quality)
    if wanted in installed:
        return wanted, ""
    for name in ["small.en", "large-v3-turbo", "base.en", "distil-large-v3.5", "small", "base"]:
        if name in installed:
            label = config.MODELS[settings.quality][2]
            return name, f"Using {name} until the {label} model is downloaded"
    return None, "No speech model downloaded yet"

