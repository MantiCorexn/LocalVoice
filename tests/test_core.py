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
    {"quality": "../../evil"}, {"language": "bn"}, {"hotkey_vk": 0x1B, "hotkey_mods": 2},
    {"hotkey_vk": 0x41, "hotkey_mods": 0}, {"hotkey_vk": 0x41, "hotkey_mods": 4},  # Shift alone
    {"hotkey_vk": True, "hotkey_mods": 2}, {"remove_fillers": "yes"}, {"hotkey_mods": 0x41 | 0x100},
    {"microphone": "a\x00b"}, {"hotkey_label": "<script>" * 20},
])
def test_tampered_values_fall_back(tmp_path, payload):
    path = tmp_path / "s.json"
    path.write_text(json.dumps(payload))
    s = config.SettingsStore(path).load()
    d = config.Settings()
    assert s.quality == d.quality and not hasattr(s, "language")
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
        assert config.model_name(q) in _MODELS
        assert config.model_name(q) == "large-v3-turbo" or config.model_name(q).endswith(".en")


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
    p = textproc.build_prompt("AIUB, NestJS")
    assert p.startswith("AIUB, NestJS.") and "?" in p and p.count(".") >= 3
    assert textproc.build_prompt("") == textproc.STYLE_PROMPT


def test_prompt_echo_is_removed_but_real_text_kept():
    prompt = textproc.build_prompt("AIUB, NestJS")
    assert textproc.strip_prompt_echo("Thanks for the update, it looks good.", prompt) == ""
    assert textproc.strip_prompt_echo("AIUB, NestJS.", prompt) == ""
    assert textproc.strip_prompt_echo("I study at AIUB and use NestJS.", prompt) == "I study at AIUB and use NestJS."
    # Real dictation is never edited, even if it contains a prompt sentence.
    assert textproc.strip_prompt_echo("Sure, that works. Send it today.", prompt) == "Sure, that works. Send it today."
    assert textproc.strip_prompt_echo("Hello.", prompt) == "Hello."
    assert textproc.strip_prompt_echo("Sure, that works.", prompt) == "Sure, that works."
    assert textproc.strip_prompt_echo("Hello. Thanks for the update, it looks good.", prompt) == ""


# ---------------- long dictation: pause-aligned pieces ----------------
from localvoice import engine  # noqa: E402

SR = 16000


def _speech(*ranges):
    return [{"start": int(a * SR), "end": int(b * SR)} for a, b in ranges]


def test_short_dictation_is_one_piece():
    chunks = engine.plan_chunks(_speech((0.5, 3.0), (3.6, 6.0)), 7 * SR)
    assert len(chunks) == 1 and chunks[0][0] < 0.5 * SR and chunks[0][1] > 6.0 * SR


def test_long_dictation_split_at_pauses_under_window():
    # 70 s of speech in ~6 s phrases with short pauses, like real dictation.
    phrases, t = [], 0.4
    while t < 70:
        phrases.append((t, t + 5.6))
        t += 6.0
    chunks = engine.plan_chunks(_speech(*phrases), 72 * SR)
    assert len(chunks) >= 3
    for (s, e) in chunks:
        assert e - s <= engine.CHUNK_SECONDS * SR  # fits one Whisper window: prompt applies
    for (a, b), (c, d) in zip(chunks, chunks[1:]):
        assert b <= c  # no overlap, no word transcribed twice
    for a, b in phrases:  # every phrase lies fully inside one piece: no word cut in half
        assert any(s <= a * SR and b * SR <= e for s, e in chunks)


def test_transcribe_gives_every_piece_the_punctuation_prompt(monkeypatch):
    import faster_whisper.vad as vad

    calls = []

    class Seg:
        def __init__(self, text):
            self.text = text

    class Info:
        language = "en"

    class FakeModel:
        def transcribe(self, audio, **kw):
            calls.append((len(audio), kw))
            return iter([Seg(f" Sentence {len(calls)}.")]), Info()

    phrases = [(0.4 + 6 * i, 6.0 + 6 * i) for i in range(10)]  # ~60 s
    monkeypatch.setattr(vad, "get_speech_timestamps", lambda audio, opts=None, **k: _speech(*phrases))
    eng = engine.Engine()
    eng._model, eng.loaded = FakeModel(), ("distil-large-v3.5", "cpu")
    s = config.Settings()
    s.vocabulary = "AIUB"
    res = eng.transcribe(np.zeros(62 * SR, dtype=np.float32), s)
    assert len(calls) >= 3
    for n, kw in calls:
        assert n <= engine.CHUNK_SECONDS * SR
        assert kw["initial_prompt"].startswith("AIUB.") and "?" in kw["initial_prompt"]
        assert kw["vad_filter"] is False and kw["language"] == "en"
    assert res.text.startswith("Sentence 1.") and res.text.count(".") == len(calls)
    # Each later piece also sees the end of the previous piece, in Whisper's standard mode.
    assert "Sentence 1." in calls[1][1]["initial_prompt"]
    assert calls[1][1]["initial_prompt"].index("?") < calls[1][1]["initial_prompt"].index("Sentence 1.")
    assert all(kw["without_timestamps"] is False for _, kw in calls)


def test_accurate_is_full_whisper_and_old_models_are_only_stand_ins():
    s = config.Settings()
    s.quality = "accurate"
    assert config.model_name("accurate") == "large-v3-turbo"
    assert engine.pick_model(s, {"large-v3-turbo", "distil-large-v3.5"})[0] == "large-v3-turbo"
    name, note = engine.pick_model(s, {"distil-large-v3.5"})
    assert name == "distil-large-v3.5" and "until" in note
    assert engine.pick_model(s, set())[0] is None
    assert config.RETIRED == {"distil-large-v3.5", "small", "base"}

# ---------------- multi-token characters split across Whisper segments ----------------
def test_characters_split_across_segments_decode_cleanly():
    word = "আমি ভালো আছি।"
    raw = list(word.encode("utf-8"))  # fake tokenizer: one token per byte

    class Tok:
        def token_to_id(self, s):
            return 50257

        def decode(self, ids):
            return bytes(ids).decode("utf-8", errors="replace")

    class Seg:
        def __init__(self, tokens):
            self.tokens = tokens
            self.text = Tok().decode([t for t in tokens if t < 256])

    class Model:
        hf_tokenizer = Tok()

    cut = 4  # falls inside the 3-byte letter "আ"/"ম"
    segs = [Seg(raw[:cut] + [50364]), Seg([50400] + raw[cut:])]  # with timestamp tokens
    assert "�" in " ".join(s.text for s in segs)  # the old way: broken letters
    assert engine.join_segments(Model(), segs) == word  # the new way: intact
    assert "�" not in textproc.finalize("ভালো�", fillers=False, trailing_space=False)


# ---------------- themes ----------------
from localvoice import theme  # noqa: E402


def _lum(hex_color):
    def ch(v):
        v = v / 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * ch(r) + 0.7152 * ch(g) + 0.0722 * ch(b)


def contrast(a, b):
    la, lb = sorted((_lum(a), _lum(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def test_both_themes_define_every_colour():
    assert set(theme.PALETTES["dark"]) == set(theme.PALETTES["light"])
    for name in theme.THEMES:
        css = theme.window_style(name, "/x/chevron.png")
        assert "$" not in css and "#" in css
        assert "$" not in theme.menu_style(name)


@pytest.mark.parametrize("name", theme.THEMES)
def test_theme_text_is_readable(name):
    p = theme.PALETTES[name]
    pairs = [("text", "bg"), ("text", "card"), ("muted", "card"), ("muted", "bg"), ("field", "card"),
             ("ok", "card"), ("warn", "card"), ("error", "card"), ("muted", "row"),
             ("welcome_text", "welcome_bg"), ("seg_checked_text", "seg_checked"), ("capture_text", "capture_bg"),
             ("seg_text", "input")]
    for fg, bg in pairs:
        assert contrast(p[fg], p[bg]) >= 4.5, (name, fg, bg, round(contrast(p[fg], p[bg]), 2))
    assert contrast("#FFFFFF", p["primary"]) >= 4.5, (name, "primary button")
    for kind in ("ready", "error", "paused", "busy"):
        fg, bg = theme.chip(name, kind)
        assert contrast(fg, bg) >= 4.5, (name, "chip", kind)
    pill_bg = "#%02X%02X%02X" % theme.rgba(p["pill_bg"])[:3]
    assert contrast(p["pill_text"], pill_bg) >= 4.5 and contrast(p["pill_muted"], pill_bg) >= 4.5


def test_theme_setting_is_validated(tmp_path):
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"theme": "light"}))
    assert config.SettingsStore(path).load().theme == "light"
    path.write_text(json.dumps({"theme": "neon"}))
    assert config.SettingsStore(path).load().theme == "dark"
