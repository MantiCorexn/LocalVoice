"""Pure text post-processing (no Windows or model dependencies, fully unit-tested)."""
from __future__ import annotations

import re

_SENTINEL = "\x00"

# Standalone filler words, optionally wrapped in the commas Whisper puts around them:
# "I think, uh, we should"  ->  "I think we should"
_FILLER = re.compile(
    r"(?:,\s*)?(?<![\w'\-])(?:u+h+m*|u+m+|e+r+m+|h+m+|m+h*m+)(?![\w'\-])(?:\s*,)?",
    re.IGNORECASE,
)

# What Whisper tends to invent when it hears (near) silence.
_HALLUCINATIONS = {
    "you",
    "thank you",
    "thanks",
    "thank you very much",
    "thanks for watching",
    "thank you for watching",
    "thank you so much for watching",
    "bye",
    "subtitles by the amaraorg community",
    "please subscribe",
}


def remove_fillers(text: str) -> str:
    if not text:
        return text
    marked = _FILLER.sub(" " + _SENTINEL + " ", text)
    if _SENTINEL not in marked:
        return text

    out = []
    capitalize_next = False
    chars = marked
    for i, ch in enumerate(chars):
        if ch == _SENTINEL:
            before = "".join(out).rstrip()
            # A filler removed at the start of a sentence: capitalize what follows.
            if not before or before[-1] in ".!?":
                capitalize_next = True
            continue
        if capitalize_next and ch.isalpha():
            out.append(ch.upper())
            capitalize_next = False
            continue
        if capitalize_next and not ch.isspace() and ch not in ",.!?;:":
            capitalize_next = False
        out.append(ch)

    result = "".join(out)
    result = re.sub(r"\s+", " ", result)
    result = re.sub(r"\s+([,.!?;:])", r"\1", result)  # "word ." -> "word."
    result = re.sub(r"([,;:])(?:\s*[,;:])+", r"\1", result)  # ", ," -> ","
    result = re.sub(r"^[\s,;:.\u2026]+", "", result)  # no leading comma/ellipsis
    result = re.sub(r"[,;:]\s*([.!?])", r"\1", result)  # ", ." -> "."
    return result.strip()


def is_hallucination(text: str, speech_seconds: float) -> bool:
    """True for the stock phrases Whisper invents from silence or noise."""
    key = re.sub(r"[^\w ]", "", text.lower()).strip()
    key = re.sub(r"\s+", " ", key)
    return key in _HALLUCINATIONS and speech_seconds < 1.5


# Whisper copies the punctuation style of its prompt (OpenAI documents this), so a
# short, well-punctuated lead-in gives sentences, commas and full stops instead of
# one long run-on line.
STYLE_PROMPTS = {
    "en": "Hello. Thanks for the update, it looks good. Can we talk tomorrow? Sure, that works.",
    "bn": "হ্যালো। আপডেটের জন্য ধন্যবাদ, দেখতে ভালো লাগছে। কাল কি কথা বলা যাবে? ঠিক আছে।",
}


def build_prompt(vocabulary: str, language: str) -> str | None:
    """Custom words first (spelling), then the punctuation-style sentences."""
    parts = []
    vocab = vocabulary.strip().rstrip(".,;")
    if vocab:
        parts.append(vocab + ".")
    style = STYLE_PROMPTS.get(language)
    if style:
        parts.append(style)
    return " ".join(parts) or None


def strip_prompt_echo(text: str, prompt: str | None) -> str:
    """On near-silence Whisper sometimes just repeats its prompt.

    Only output made up entirely of prompt sentences is dropped. Real dictation is
    never edited, even if you happen to say one of those sentences.
    """
    if not prompt or not text:
        return text
    def norm(x):
        return re.sub(r"[^\w]+", " ", x.lower()).strip()
    pieces = {norm(p) for p in re.split(r"(?<=[.?!।])\s+", prompt) if norm(p)}
    said = [norm(p) for p in re.split(r"(?<=[.?!।])\s+", text) if norm(p)]
    if said and all(p in pieces for p in said):
        vocab_only = len(said) == 1 and said[0] == next(iter(
            [norm(p) for p in re.split(r"(?<=[.?!।])\s+", prompt)][:1]), "")
        if len(said) >= 2 or vocab_only or len(said[0].split()) >= 4:
            return ""
    return text


def tail_words(text: str, n: int) -> str:
    words = text.split()
    return " ".join(words[-n:])


def finalize(text: str, *, fillers: bool, trailing_space: bool) -> str:
    text = text.replace("\r", " ").replace("\n", " ")  # never press Enter in the user's app
    text = re.sub(r"\s+", " ", text).strip()
    if fillers:
        text = remove_fillers(text)
    if text and trailing_space:
        text += " "
    return text


def word_count(text: str) -> int:
    return len(text.split())
