"""Number formatting shared by the renderer and the citation builder."""
from __future__ import annotations

import json


def num(x):
    """Round to cents and drop a trailing .0, matching the worked plans."""
    if x is None:
        return None
    if isinstance(x, bool):
        return x
    r = round(float(x) + 0.0, 2)
    return int(r) if r == int(r) else r


def money(x) -> str:
    v = num(x)
    sign, v = ("-", -v) if v < 0 else ("", v)
    return sign + (f"${v:,}" if isinstance(v, int) else f"${v:,.2f}")


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
