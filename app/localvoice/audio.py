"""Microphone capture. Audio lives only in RAM and is wiped after each dictation.

The input stream is opened only while you are dictating, so the Windows
"microphone in use" indicator is on only when LocalVoice is actually listening.
"""
from __future__ import annotations

import logging
import threading
import time

import numpy as np

log = logging.getLogger(__name__)

TARGET_RATE = 16000  # what Whisper expects
MAX_SECONDS = 300  # hard cap: 5 minutes per dictation


class MicrophoneError(RuntimeError):
    pass


def _sd():
    import sounddevice as sd  # imported lazily so a broken audio stack can't stop the UI

    return sd


def list_input_devices() -> list[str]:
    """Input devices of the default host API (avoids 4 duplicates per mic on Windows)."""
    try:
        sd = _sd()
        default_in = sd.default.device[0]
        hostapi = sd.query_devices(default_in)["hostapi"] if default_in is not None and default_in >= 0 else 0
        names = []
        for dev in sd.query_devices():
            if dev["max_input_channels"] > 0 and dev["hostapi"] == hostapi and dev["name"] not in names:
                names.append(dev["name"])
        return names
    except Exception:
        log.exception("Could not list microphones")
        return []


def _device_index(name: str):
    if not name:
        return None  # system default
    sd = _sd()
    default_in = sd.default.device[0]
    hostapi = sd.query_devices(default_in)["hostapi"] if default_in is not None and default_in >= 0 else 0
    for idx, dev in enumerate(sd.query_devices()):
        if dev["name"] == name and dev["max_input_channels"] > 0 and dev["hostapi"] == hostapi:
            return idx
    log.warning("Saved microphone not found; using the default one")
    return None


def resample(audio: np.ndarray, src_rate: int, dst_rate: int = TARGET_RATE) -> np.ndarray:
    """Band-limited resampling (windowed-sinc low-pass, then interpolation)."""
    if src_rate == dst_rate or audio.size == 0:
        return audio.astype(np.float32, copy=False)
    if dst_rate < src_rate:
        cutoff = 0.5 * dst_rate / src_rate * 0.95  # cycles per sample
        taps = 101
        n = np.arange(taps) - (taps - 1) / 2
        kernel = np.sinc(2 * cutoff * n) * np.hamming(taps)
        kernel /= kernel.sum()
        audio = np.convolve(audio, kernel, mode="same")
    n_out = int(round(audio.size * dst_rate / src_rate))
    t_out = np.linspace(0, audio.size - 1, n_out)
    return np.interp(t_out, np.arange(audio.size), audio).astype(np.float32)


class Recorder:
    def __init__(self):
        self._lock = threading.Lock()
        self._stream = None
        self._chunks: list[np.ndarray] = []
        self._frames = 0
        self._rate = TARGET_RATE
        self._started = 0.0
        self.level = 0.0  # 0..1, smoothed, for the on-screen meter
        self.peak = 0.0

    @property
    def active(self) -> bool:
        return self._stream is not None

    @property
    def seconds(self) -> float:
        return time.monotonic() - self._started if self.active else 0.0

    def start(self, device_name: str = "") -> None:
        if self.active:
            return
        sd = _sd()
        try:
            device = _device_index(device_name)
        except Exception as exc:
            raise MicrophoneError("No microphone found") from exc

        self._chunks, self._frames, self.level, self.peak = [], 0, 0.0, 0.0
        last_error = None
        rates = [TARGET_RATE]
        try:
            info = sd.query_devices(device if device is not None else sd.default.device[0])
            rates.append(int(info["default_samplerate"]))
        except Exception:
            rates.append(48000)
        for rate in dict.fromkeys(rates):
            try:
                stream = sd.InputStream(
                    device=device, channels=1, samplerate=rate, dtype="float32",
                    blocksize=int(rate * 0.03), callback=self._callback,
                )
                stream.start()
            except Exception as exc:  # unsupported rate or device busy: try the next one
                last_error = exc
                continue
            self._rate, self._stream, self._started = rate, stream, time.monotonic()
            return
        log.error("Microphone failed to open: %s", type(last_error).__name__)
        raise MicrophoneError("Couldn't open the microphone") from last_error

    def _callback(self, indata, frames, _time, _status):
        mono = indata[:, 0]
        with self._lock:
            if self._frames >= MAX_SECONDS * self._rate:
                return
            self._chunks.append(mono.copy())
            self._frames += frames
        rms = float(np.sqrt(np.mean(mono * mono))) if frames else 0.0
        target = min(1.0, rms * 12.0)
        self.level = target if target > self.level else self.level * 0.80 + target * 0.20
        self.peak = max(self.peak, float(np.max(np.abs(mono))) if frames else 0.0)

    def _close(self):
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                log.exception("Error closing microphone")

    def stop(self) -> np.ndarray:
        """Stop and return 16 kHz mono float32 audio. Internal buffers are wiped."""
        self._close()
        with self._lock:
            chunks, self._chunks, self._frames = self._chunks, [], 0
        self.level = 0.0
        if not chunks:
            return np.zeros(0, dtype=np.float32)
        audio = np.concatenate(chunks)
        for c in chunks:
            c.fill(0)
        return resample(audio, self._rate)

    def cancel(self) -> None:
        audio = self.stop()
        audio.fill(0)
