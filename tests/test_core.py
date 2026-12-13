import ctypes
import json
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

from localvoice import audio, config, textproc, win32  # noqa: E402


# ---------------- settings validation ----------------
def test_defaults_roundtrip(tmp_path):
    store = config.SettingsStore(tmp_path / "s.json")
    s = store.load()
    assert s.hotkey_label == "Ctrl + Alt + Space"
    s.quality = "fast"
    store.save(s)
    assert store.load().quality == "fast"


@pytest.mark.parametrize("payload", [
    {"quality": "../../evil"}, {"language": "xx"}, {"hotkey_vk": 0x1B, "hotkey_mods": 2},
    {"hotkey_vk": 0x41, "hotkey_mods": 0}, {"hotkey_vk": 0x41, "hotkey_mods": 4},  # Shift alone
    {"hotkey_vk": True, "hotkey_mods": 2}, {"remove_fillers": "yes"}, {"hotkey_mods": 0x41 | 0x100},
    {"microphone": "a\x00b"}, {"hotkey_label": "<script>" * 20},
])
def test_tampered_values_fall_back(tmp_path, payload):
    path = tmp_path / "s.json"
    path.write_text(json.dumps(payload))
    s = config.SettingsStore(path).load()
    d = config.Settings()
    assert s.quality == d.quality and s.language == d.language
    assert (s.hotkey_vk, s.hotkey_mods, s.hotkey_label) == (d.hotkey_vk, d.hotkey_mods, d.hotkey_label)
    assert isinstance(s.remove_fillers, bool) and "\x00" not in s.microphone


def test_corrupt_file_uses_defaults(tmp_path):
    path = tmp_path / "s.json"
    path.write_text("{not json")
    assert config.SettingsStore(path).load() == config.Settings()
    assert (tmp_path / "s.broken.json").exists()


def test_vocab_is_cleaned_and_capped():
    v = config.clean_vocabulary("AIUB,\n\tNestJS\x07 " + "x" * 2000)
    assert "\n" not in v and "\x07" not in v and len(v) <= config.MAX_VOCAB_CHARS


def test_model_names_exist_in_faster_whisper():
    from faster_whisper.utils import _MODELS
    for q in config.MODELS:
        for lang in config.LANGUAGES:
            assert config.model_name(q, lang) in _MODELS


# ---------------- text post-processing ----------------
@pytest.mark.parametrize("raw, expected", [
    ("Um, so I think we should go.", "So I think we should go."),
    ("I think, uh, we should go.", "I think we should go."),
    ("That's fine. Um, let's go.", "That's fine. Let's go."),
    ("We go, uh.", "We go."),
    ("Uhm... okay", "Okay"),
    ("The umbrella is under the hum of the drum.", "The umbrella is under the hum of the drum."),
    ("Uh-oh, that broke.", "Uh-oh, that broke."),
    ("Hmm, mm, erm, right.", "Right."),
    ("No fillers here.", "No fillers here."),
])
def test_remove_fillers(raw, expected):
    assert textproc.remove_fillers(raw) == expected


def test_finalize_never_contains_enter_or_tab():
    out = textproc.finalize("line one\nline two\r\n\tend", fillers=False, trailing_space=True)
    assert "\n" not in out and "\r" not in out and "\t" not in out and out.endswith(" ")


def test_hallucination_filter():
    assert textproc.is_hallucination("Thank you.", 0.4)
    assert not textproc.is_hallucination("Thank you.", 3.0)
    assert not textproc.is_hallucination("Thank you for the report.", 0.4)


# ---------------- audio ----------------
def test_resample_48k_to_16k_keeps_speech_band_and_length():
    sr = 48000
    t = np.arange(sr) / sr
    tone = np.sin(2 * np.pi * 440 * t).astype(np.float32)
    alias = np.sin(2 * np.pi * 15000 * t).astype(np.float32)  # above 8 kHz must be removed
    out = audio.resample(tone + alias, sr)
    assert out.dtype == np.float32 and abs(out.size - 16000) <= 1
    spec = np.abs(np.fft.rfft(out[1000:-1000]))
    freqs = np.fft.rfftfreq(out[1000:-1000].size, 1 / 16000)
    assert freqs[np.argmax(spec)] == pytest.approx(440, abs=3)
    alias_bin = spec[np.argmin(np.abs(freqs - 1000))]  # 15 kHz would fold to 1 kHz
    assert alias_bin < spec.max() * 0.02


def test_resample_noop():
    x = np.ones(100, dtype=np.float32)
    assert audio.resample(x, 16000) is x or np.array_equal(audio.resample(x, 16000), x)


# ---------------- Win32 structures ----------------
def test_input_struct_matches_windows_x64_layout():
    assert ctypes.sizeof(win32.INPUT) == 40  # sizeof(INPUT) on 64-bit Windows
    assert ctypes.sizeof(win32.KEYBDINPUT) == 24


def test_unicode_inputs_handle_bangla_and_emoji_and_strip_enter():
    evs = win32.build_unicode_inputs("a\nকি😀")
    units = [e.ki.wScan for e in evs[::2]]
    assert units[0] == ord("a") and units[1] == ord(" ")  # newline became a space
    assert units[2:4] == [0x0995, 0x09BF]  # Bengali KA + vowel sign I
    assert units[4:6] == [0xD83D, 0xDE00]  # emoji as a surrogate pair
    assert all(e.ki.dwFlags & win32.KEYEVENTF_UNICODE for e in evs)
    assert len(evs) == 12


# ---------------- punctuation prompt ----------------
def test_build_prompt_has_punctuated_style_and_vocab_first():
    p = textproc.build_prompt("AIUB, NestJS", "en")
    assert p.startswith("AIUB, NestJS.") and "?" in p and p.count(".") >= 3
    assert textproc.build_prompt("", "auto") is None
    assert "।" in textproc.build_prompt("", "bn")


def test_prompt_echo_is_removed_but_real_text_kept():
    prompt = textproc.build_prompt("AIUB, NestJS", "en")
    assert textproc.strip_prompt_echo("Thanks for the update, it looks good.", prompt) == ""
    assert textproc.strip_prompt_echo("AIUB, NestJS.", prompt) == ""
    assert textproc.strip_prompt_echo("I study at AIUB and use NestJS.", prompt) == "I study at AIUB and use NestJS."
    # Real dictation is never edited, even if it contains a prompt sentence.
    assert textproc.strip_prompt_echo("Sure, that works. Send it today.", prompt) == "Sure, that works. Send it today."
    assert textproc.strip_prompt_echo("Hello.", prompt) == "Hello."
    assert textproc.strip_prompt_echo("Sure, that works.", prompt) == "Sure, that works."
    assert textproc.strip_prompt_echo("Hello. Thanks for the update, it looks good.", prompt) == ""
