"""Interval arithmetic for rates with unresolved units.

A rate is observed/denominator. When some units are unresolved and each can
add at most ``per_unit`` events, the true rate lies in [low, high]. A gate is
met only if its worst side meets the threshold, fails if its best side fails,
and is undetermined otherwise. The same helpers give headroom (how many extra
events still meet the threshold) and stress tests (+k events).
"""
from __future__ import annotations

import math

EPS = 1e-9


def meets(value: float, op: str, threshold: float) -> bool:
    if op == "<=":
        return value <= threshold + EPS
    if op == ">=":
        return value >= threshold - EPS
    if op == "==":
        return abs(value - threshold) <= EPS
    raise ValueError(op)


def interval(observed: int, denominator: int, unresolved: int = 0, per_unit: int = 1) -> tuple[float, float]:
    lo = 100.0 * observed / denominator
    hi = 100.0 * (observed + unresolved * per_unit) / denominator
    return lo, hi


def verdict(lo: float, hi: float, op: str, threshold: float) -> bool | None:
    """True if every value in [lo, hi] meets, False if none does, else None."""
    worst, best = (hi, lo) if op == "<=" else (lo, hi)
    if meets(worst, op, threshold):
        return True
    if not meets(best, op, threshold):
        return False
    return None


def headroom(numerator: int, denominator: int, op: str, threshold: float) -> int:
    """Most additional adverse events that still meet the threshold (negative if already failing)."""
    if op == "<=":
        return math.floor(threshold * denominator / 100.0 - numerator + EPS)
    return math.floor(numerator - threshold * denominator / 100.0 + EPS)


def stressed_rate(numerator: int, denominator: int, k: int, op: str) -> float:
    """Rate after k more adverse events (more failures for a ceiling, fewer successes for a floor)."""
    return 100.0 * (numerator + k if op == "<=" else numerator - k) / denominator
