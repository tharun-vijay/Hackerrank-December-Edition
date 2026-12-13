"""Shared text helpers: sentence splitting, number words, stems and the
case-local vocabulary used to resolve metric phrases without hard-coding names."""
from __future__ import annotations

import re

NUMBER_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
                "seven": 7, "eight": 8, "nine": 9, "ten": 10, "once": 1}
STOP = {"the", "a", "an", "of", "in", "and", "rate", "share", "per", "for", "to", "on", "at", "by", "with",
        "separate", "review", "any", "all", "each", "every", "this", "that", "its", "their"}
MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august",
          "september", "october", "november", "december"]


def sentences_with_offsets(text: str) -> list[tuple[int, int, str]]:
    out, start = [], 0
    for m in re.finditer(r"(?<=[.?!])\s+", text):
        out.append((start, m.start(), text[start:m.start()]))
        start = m.end()
    if start < len(text):
        out.append((start, len(text), text[start:]))
    return [(s, e, t) for s, e, t in out if t.strip()]


def to_number(token: str) -> float | None:
    token = token.lower().replace(",", "")
    if token in NUMBER_WORDS:
        return float(NUMBER_WORDS[token])
    try:
        return float(token)
    except ValueError:
        return None


def numbers_in(text: str) -> set[float]:
    """Every number a sentence states, as digits or number words."""
    vals = {float(x.replace(",", "")) for x in re.findall(r"\d+(?:,\d{3})*(?:\.\d+)?", text)}
    vals |= {float(v) for w, v in NUMBER_WORDS.items() if re.search(rf"\b{w}\b", text, re.I)}
    return vals


def stem(word: str) -> str:
    w = word.lower()
    for suf in ("ings", "ing", "ions", "ion", "es", "s", "ed"):
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            return w[: -len(suf)]
    return w


def tokens(text: str) -> set[str]:
    return {stem(t) for t in re.findall(r"[a-z]+", text.lower()) if t not in STOP}


def resolve_phrase(phrase: str, vocabulary: list[str]) -> tuple[str | None, list[str]]:
    """Best vocabulary entry for a phrase by shared word stems.

    Returns (name, candidates). ``name`` is None when nothing matches or the
    best score is shared by several entries (ambiguous), so the caller can flag
    it instead of guessing.
    """
    want = tokens(phrase)
    scored = sorted(((len(want & tokens(v.replace("_", " "))), v) for v in vocabulary), reverse=True)
    scored = [(s, v) for s, v in scored if s > 0]
    if not scored:
        return None, []
    top = [v for s, v in scored if s == scored[0][0]]
    return (top[0] if len(top) == 1 else None), [v for _, v in scored[:3]]
