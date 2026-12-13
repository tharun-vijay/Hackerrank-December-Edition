"""Number audit: every number in a question must be accounted for.

A number is explained when it equals a request field or a value in one of the
case's records (deliveries, reports, caps, limits, video segments), when it
appears in the case's own creative or brief text (product names, prices), when
it is part of an alphanumeric token (``Fold8``), or when a statement consumed
it. Anything left is unexplained: the sentence goes to the fallback reader and
is flagged, so a missing rule can never pass silently.
"""
from __future__ import annotations

import re

from .vocab import numbers_in, sentences_with_offsets

NUM_RX = re.compile(r"(?<![\w.$])\$?(\d+(?:,\d{3})*(?:\.\d+)?)(?![\w])")
DATE_RX = re.compile(r"\d{4}-\d{2}-\d{2}")
ID_RX = re.compile(r"\b(?:ad|delivery|scope|case|campaign)_\d+\b")


def explained_values(ds, req: dict) -> tuple[set[float], set[str], str]:
    vals: set[float] = {req["budget_usd"], req["secondary_limit_pct"]}
    for k in ("outcome_value_usd", "incentive_cost_usd"):
        if req.get(k) is not None:
            vals.add(req[k])
    dates = {req["as_of"], req["decision_deadline"]}
    corpus = [ds.briefs.get(req["campaign_id"], {}).get("text", "")]
    for a in ds.ads.values():
        if a["campaign_id"] == req["campaign_id"]:
            corpus += [a["ad_copy"] or "", a["cta"] or ""]
    for s in ds.scopes_by_case.get(req["case_id"], []):
        if s["max_spend_usd"] is not None:
            vals.add(s["max_spend_usd"])
        for l in ds.limits_by_scope.get(s["scope_id"], []):
            vals |= {x for x in (l["max_spend_usd"], l["remaining_capacity"]) if x is not None}
            dates |= {l["effective_on"], l["reported_on"]}
            corpus.append(l["reason"])
        for d in ds.deliveries_by_scope.get(s["scope_id"], []):
            vals |= {x for x in (d["spend_usd"], d["impressions"], d["clicks"], d["interactions"], d["video_starts"]) if x is not None}
            dates.add(d["delivery_date"])
            for r in ds.outcomes_by_delivery.get(d["delivery_id"], []):
                if r["count"] is not None:
                    vals.add(r["count"])
                dates |= {r["reported_on"], r["settles_on"]}
            for r in ds.secondary_by_delivery.get(d["delivery_id"], []):
                vals |= {x for x in (r["numerator"], r["denominator"], r["window_days"]) if x is not None}
                dates |= {r["reported_on"], r["settles_on"]}
            for g in ds.segments_by_delivery.get(d["delivery_id"], []):
                vals |= {g["segment_start_ms"] / 1000, g["segment_end_ms"] / 1000, g["playbacks_at_start"],
                         g["playbacks_at_end"], g["cta_clicks"] or 0}
    text_vals = set()
    for t in corpus:
        text_vals |= numbers_in(t)
    return vals | text_vals, {d for d in dates if d}, " ".join(corpus)


def audit_question(ds, req: dict, statements: list[dict]) -> dict:
    q = req["question"]
    consumed = [sp for st in statements for sp in st.get("spans", [])]
    vals, dates, _ = explained_values(ds, req)
    masked = ID_RX.sub(lambda m: " " * len(m.group(0)), q)
    unexplained, sentences = [], []
    for m in DATE_RX.finditer(masked):
        used = any(a <= m.start() and m.end() <= b or (m.start() <= a and b <= m.end()) for a, b in consumed)
        if m.group(0) not in dates and not used and not any(st.get("effective_on") == m.group(0) for st in statements):
            unexplained.append({"value": m.group(0), "kind": "date", "at": m.start()})
    masked = DATE_RX.sub(lambda m: " " * len(m.group(0)), masked)
    for m in NUM_RX.finditer(masked):
        a, b = m.start(1), m.end(1)
        if any(x <= a and b <= y for x, y in consumed):
            continue
        v = float(m.group(1).replace(",", ""))
        if v in vals:
            continue
        unexplained.append({"value": m.group(0), "kind": "number", "at": a})
    for s0, s1, s in sentences_with_offsets(q):
        if any(s0 <= u["at"] < s1 for u in unexplained):
            sentences.append(s)
    for u in unexplained:
        u.pop("at")
    return {"unexplained": unexplained, "sentences": sentences}


def audit_rationale(text: str, facts: list[dict], req: dict, labels: dict, allocations: list[dict]) -> dict:
    """Every number and date in the rationale must come from a fact, and no
    funded placement may read as held back (same ad, same scope name)."""
    from .answers import MD_RX, md, numbers_of
    allowed = {float(x) for f in facts for x in f["numbers"]} | {float(req["budget_usd"]), float(req["secondary_limit_pct"])}
    untraceable = [x for x in numbers_of(text) if not any(abs(x - a) < 0.006 for a in allowed)]
    fact_dates = {md(d) for f in facts for d in f["dates"]}
    bad_dates = [m.group(0) for m in MD_RX.finditer(text) if m.group(0) not in fact_dates]
    funded = {(a["ad_id"], a["scope_id"]) for a in allocations}
    funded_names = {(ad, labels[sid]) for ad, sid in funded}
    contradictions = [f["text"] for f in facts if f.get("used") and f["kind"] in ("alternative", "timing") and f.get("subject")
                      and tuple(f["subject"]) not in funded and (f["subject"][0], labels[f["subject"][1]]) in funded_names]
    return {"untraceable_numbers": untraceable, "untraceable_dates": bad_dates, "contradictions": contradictions,
            "words": len(text.split())}
