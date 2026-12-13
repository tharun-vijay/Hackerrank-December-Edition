"""Citations derived from the decision's own sources.

Every output claim cites the records it rests on:
  - the request (budget, limit, cutoff);
  - each reported metric row: its scope, outcome and secondary reports, and
    the ad limit applied to it;
  - each allocation: the funded deliveries and the constraint that set the amount;
  - each distinct exclusion reason: the strongest pair it excluded (best on
    the client's metric and largest on outcome volume) with the record behind
    the reason;
  - completed comparisons, reference deliveries and question-supplied options.
"""
from __future__ import annotations

from .render_util import money, num


def reason_class(reason: str) -> str:
    words = reason.split(" ", 1)[1] if " " in reason else reason
    for key in ("not eligible", "fails", "pending", "unavailable", "is $0", "needs at least", "zero qualifying",
                "does not cover", "not positive", "not settled", "needs zero", "peer"):
        if key in words:
            return key
    return words


def strongest_exclusions(decision: dict) -> list[dict]:
    rows = [e for e in decision["metric_rows"] if e["excluded_because"] and e["pair"]["outcomes"]]
    by_class: dict[str, list[dict]] = {}
    for e in rows:
        by_class.setdefault(reason_class(e["excluded_because"][0]), []).append(e)
    picked = []
    for cls, group in by_class.items():
        for e in (max(group, key=lambda e: (e["efficiency"] or 0, e["pair"]["outcomes"])),
                  max(group, key=lambda e: (e["pair"]["outcomes"], e["efficiency"] or 0))):
            if e not in picked:
                picked.append(e)
    picked.sort(key=lambda e: -(e["efficiency"] or 0))
    return picked


def citations(req: dict, evidence: dict, decision: dict) -> list[dict]:
    refs, seen = [], set()

    def add(source_id, detail):
        if source_id and source_id not in seen:
            seen.add(source_id)
            refs.append({"source_id": source_id, "detail": detail})

    scopes = {s["scope_id"]: s for s in evidence["scopes"]}
    add(req["case_id"], f"{money(req['budget_usd'])} to allocate; {req['secondary_metric']} {req['secondary_operator']} "
                        f"{num(req['secondary_limit_pct'])}%; as_of {req['as_of']}")
    # reported metric rows
    for e in decision["metric_rows"]:
        p = e["pair"]
        if not p["eligible"]:
            continue
        s = scopes[p["scope_id"]]
        cap = "no scope cap" if s["max_spend_usd"] is None else f"cap {money(s['max_spend_usd'])}"
        add(s["scope_id"], f"{s['region']} {s['audience']} on {s['channel']}: eligible, {cap}")
        for rid in p["outcome_report_ids"]:
            add(rid, f"{p['ad_id']} in {s['region']}: {p['outcomes'] if p['outcomes'] is not None else 'pending'} "
                     f"{req['success_event']} on {money(p['spend_usd'])} spend")
        for rid in p["sec_report_ids"]:
            if p["sec_status"] == "confirmed":
                add(rid, f"{p['ad_id']} in {s['region']}: {req['secondary_metric']} {p['sec_numerator']}/{p['sec_denominator']} = {num(p['sec_rate_pct'])}%")
            else:
                add(rid, f"{p['ad_id']} in {s['region']}: {req['secondary_metric']} {p['sec_status']}"
                         + (f", settles {p['sec_settles_on']}" if p["sec_settles_on"] else ""))
        lim = p.get("ad_limit")
        if lim:
            add(lim["limit_id"], f"{p['ad_id']} in {s['region']}: ad limit {money(lim['max_spend_usd'])}"
                                 + (" (all-or-nothing)" if lim["all_or_nothing"] else ""))
    # allocations: funded deliveries and the binding constraint
    funded = {(a["ad_id"], a["scope_id"]) for a in decision["allocations"]}
    for p in evidence["pairs"]:
        if (p["ad_id"], p["scope_id"]) in funded:
            for did in p["delivery_ids"]:
                add(did, f"{p['ad_id']} delivery in {scopes[p['scope_id']]['region']}: {money(p['spend_usd'])} spend, "
                         f"{p['impressions']:,} impressions, {p['clicks']:,} clicks")
    for step in decision.get("fill_steps", []):
        b = step.get("binding") or ""
        if ":" in b and step.get("amount_usd"):
            add(b.split(":", 1)[1], f"binding {b.split(':', 1)[0]} for {step['option_id']}")
    # strongest pair behind each exclusion reason
    for e in strongest_exclusions(decision):
        p = e["pair"]
        reason = e["excluded_because"][0].split(" ", 1)[1]
        for did in p["delivery_ids"]:
            add(did, f"{p['ad_id']} in {scopes[p['scope_id']]['region']}: {p['outcomes']} {req['success_event']} on "
                     f"{money(p['spend_usd'])} spend, held back ({reason})")
        if "not eligible" in reason:
            s = scopes[p["scope_id"]]
            add(s["scope_id"], f"{s['region']} {s['audience']} on {s['channel']}: not eligible, excluded from funding")
        for rid in p["sec_report_ids"] if ("fails" in reason or "pending" in reason) else []:
            add(rid, f"{p['ad_id']} in {scopes[p['scope_id']]['region']}: {req['secondary_metric']} "
                     + (f"{p['sec_numerator']}/{p['sec_denominator']}" if p["sec_status"] == "confirmed" else p["sec_status"]))
        if "$0" in reason and p.get("ad_limit"):
            add(p["ad_limit"]["limit_id"], f"{p['ad_id']} ad limit is $0")
    for comp in evidence["comparisons"]:
        if comp["visible"]:
            add(comp["comparison_id"], "Completed comparison of " + " vs ".join(f"{a['arm_id']} ({'/'.join(a['ad_ids'])})" for a in comp["arms"]))
    for ref in evidence["references"]:
        if ref.get("found"):
            add(ref["delivery_id"], f"Reference extract: {ref['ad_id']} ({ref['ad_source']}) in {ref['scope_id']}, "
                                    f"{'same case' if ref['same_case'] else 'other case'}, success event "
                                    f"{'present' if ref['has_success_event'] else 'absent'}")
    return refs
