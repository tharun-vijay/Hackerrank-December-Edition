"""Hybrid seam: constraints for sentences the code reader could not explain.

The code reader runs first. Sentences that still hold unexplained numbers come
here. Today this only serves cached constraints (none exist yet) and reports
the rest under ``needs_model_reading``; the model call will live inside
``read_unexplained`` and must emit constraints in the schema documented in
``constraints.py``. Every returned constraint is validated by the caller
before it can be enforced, and answers are cached by sentence hash so reruns
are repeatable.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from .constraints import SCHEMA_VERSION

CACHE_PATH = Path(__file__).resolve().parents[1] / "cache" / "rule_reader.jsonl"
_cache: dict | None = None


def cache_key(sentence: str) -> str:
    return hashlib.sha256(f"{SCHEMA_VERSION}|{sentence.strip()}".encode("utf-8")).hexdigest()


def _load() -> dict:
    global _cache
    if _cache is None:
        _cache = {}
        if CACHE_PATH.exists():
            for line in CACHE_PATH.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rec = json.loads(line)
                    _cache[rec["key"]] = rec["constraints"]
    return _cache


def read_unexplained(sentences: list[str], case_id: str) -> tuple[list[dict], list[str]]:
    """Return (cached constraints, sentences still needing a reader)."""
    cache = _load()
    found, pending = [], []
    for s in sentences:
        hit = cache.get(cache_key(s))
        if hit is None:
            pending.append(s)
            continue
        for c in hit:
            found.append({**c, "source_id": case_id, "source_text": s, "reader": "cache"})
    return found, pending
