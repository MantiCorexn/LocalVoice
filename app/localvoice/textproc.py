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
