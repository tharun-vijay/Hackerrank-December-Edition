"""Metrics, fundability and allocation over typed constraints.

Rule IDs (see POLICIES.md) are kept as a map onto the generic mechanisms:
  R3 primary metric by objective        R4 secondary metric and interval
  R5 fundable evidence                  R6 rank by objective per dollar
  R7/R10 caps over any member set       R8 priority fill (solver)
  R9 evidence thresholds                R11 value terms
  R12 all-or-nothing units, cardinality R13 interval bounds from supplements
  R14 extra metric gates                R15 projections and supplied options
"""
from __future__ import annotations

from .bounds import headroom, interval, meets, verdict
from .evidence import natural_key
from .solver import matches, solve

EPS = 1e-9


def r2(x):
    return None if x is None else round(x + 0.0, 2)


def of_type(constraints: list[dict], t: str) -> list[dict]:
    return [c for c in constraints if c["type"] == t]


# ---------------------------------------------------------------- R11 values
def value_for(req: dict, constraints: list[dict], ad_id: str, scope_id: str) -> tuple[float | None, str | None]:
    """Most specific value term covering the pair (ad+scope > ad > all), then latest."""
    terms = [c for c in of_type(constraints, "value_term") if matches(c["members"], ad_id, scope_id)]
    if not terms:
        return None, None
    spec = lambda c: (c["members"].get("ads") is not None) + (c["members"].get("scopes") is not None)  # noqa: E731
    t = max(terms, key=lambda c: (spec(c), c.get("effective_on") or ""))
    v = t["value_usd"]
    src = t["source_id"]
    if t["deduct_incentive"] and req.get("incentive_cost_usd") is not None:
        v -= req["incentive_cost_usd"]
        src += f" minus incentive {req['incentive_cost_usd']:g}"
    return v, src


# ---------------------------------------------------------------- R3 / R4 / R13
def primary_metric(req: dict, constraints: list[dict], pair: dict) -> dict:
    obj, status = req["objective"], pair["outcome_status"]
    out, spend = pair["outcomes"], pair["spend_usd"]
    m = {"name": obj, "value": None, "unit": "USD", "status": status}
    if obj == "max_confirmed_outcomes":
        m["unit"] = "count"
        if status == "confirmed":
            m["value"] = out
    elif obj == "net_value":
        v, src = value_for(req, constraints, pair["ad_id"], pair["scope_id"])
        m["value_per_outcome_usd"], m["value_source"] = v, src
        if status == "confirmed" and v is not None:
            m["value"] = r2(out * v - spend)
        elif status == "confirmed":
            m["status"] = "unavailable"
    else:
        if status == "confirmed" and out:
            m["value"] = r2(spend / out)
        elif status == "confirmed":
            m["status"] = "unavailable"
    return m


def supplement_for(constraints: list[dict], pair: dict) -> dict | None:
    """A question-supplied cohort applies to the pending report it describes:
    the one whose denominator equals the stated cohort size."""
    for c in of_type(constraints, "supplement"):
        if all(k in c for k in ("cohort_size", "unresolved", "observed")) and pair["sec_status"] == "pending" \
                and pair.get("sec_pending_denominator") == c["cohort_size"]:
            return c
    return None


def secondary_metric(req: dict, constraints: list[dict], pair: dict) -> dict:
    op, limit = req["secondary_operator"], req["secondary_limit_pct"]
    m = {"name": req["secondary_metric"], "value": None, "unit": "percent", "status": pair["sec_status"],
         "operator": op, "limit": limit, "meets_limit": None}
    if pair["sec_status"] == "confirmed":
        m["value"] = r2(pair["sec_rate_pct"])
        m["meets_limit"] = meets(pair["sec_rate_pct"], op, limit)
        m["headroom_events"] = headroom(pair["sec_numerator"], pair["sec_denominator"], op, limit)
    sup = supplement_for(constraints, pair)
    if sup:
        lo, hi = interval(sup["observed"], sup["cohort_size"], sup["unresolved"], sup.get("max_per_unresolved", 1))
        best, worst = (lo, hi) if op == "<=" else (hi, lo)
        m["best_case_value"], m["worst_case_value"] = r2(best), r2(worst)
        m["meets_limit"] = verdict(lo, hi, op, limit)
        m["bound_source"] = sup["source_id"]
    return m


def gate_check(gate: dict, pair: dict, req: dict) -> str | None:
    """R14: an extra leg-level gate from the question; None when it passes."""
    if gate["metric"] == req["secondary_metric"] and gate["unit"] == "percent":
        if pair["sec_status"] != "confirmed":
            return f"R14 {gate['metric']} not settled at the cutoff"
        ok = meets(pair["sec_rate_pct"], gate["op"], gate["threshold"])
        return None if ok else f"R14 {gate['metric']} {r2(pair['sec_rate_pct'])} fails {gate['op']} {gate['threshold']:g}"
    snap = pair.get("extra_metrics", {}).get(gate["metric"])
    if snap is None or snap["status"] != "confirmed":
        return f"R14 {gate['metric']} not settled at the cutoff"
    value = snap["numerator"] if gate["unit"] == "count" else (100.0 * snap["numerator"] / snap["denominator"] if snap["denominator"] else None)
    if value is None or not meets(value, gate["op"], gate["threshold"]):
        return f"R14 {gate['metric']} has {snap['numerator']}/{snap['denominator']}, needs {gate['op']} {gate['threshold']:g}"
    return None


def efficiency(req: dict, constraints: list[dict], pair: dict) -> float | None:
    """Objective gained per dollar of spend from the pair's own history (R6)."""
    if pair["outcome_status"] != "confirmed" or not pair["spend_usd"]:
        return None
    rate = pair["outcomes"] / pair["spend_usd"]
    if req["objective"] == "net_value":
        v, _ = value_for(req, constraints, pair["ad_id"], pair["scope_id"])
        return None if v is None else rate * v - 1.0
    return rate


def fundability(req: dict, constraints: list[dict], pair: dict, prim: dict, sec: dict, eff) -> list[str]:
    why = []
    if not pair["eligible"]:
        why.append("R2 scope not eligible")
    if pair.get("ad_source") == "peer":
        why.append("R2 peer ad")
    if prim["status"] != "confirmed" or prim["value"] is None:
        why.append(f"R5 primary {prim['status']}")
    elif not pair["outcomes"]:
        why.append("R5 zero qualifying outcomes")
    if sec["status"] != "confirmed" and sec["meets_limit"] is not True:
        why.append(f"R5 secondary {sec['status']}" + (f" (R13 worst case {sec['worst_case_value']} fails)" if "worst_case_value" in sec else ""))
    elif sec["status"] == "confirmed" and not sec["meets_limit"]:
        why.append(f"R5 secondary {sec['value']} fails {sec['operator']} {sec['limit']:g}")
    for t in of_type(constraints, "evidence_threshold"):
        if pair["outcomes"] is not None and pair["outcomes"] < t["n"]:
            why.append(f"R9 only {pair['outcomes']} confirmed outcomes, needs at least {t['n']}")
    for g in of_type(constraints, "metric_gate"):
        if g["role"] == "question" and g["scope"] == "leg":
            w = gate_check(g, pair, req)
            if w:
                why.append(w)
    for c in of_type(constraints, "creative_gate"):
        if matches(c["members"], pair["ad_id"], pair["scope_id"]):
            why.append(f"R16 creative does not meet the condition in {c['source_id']}")
    for c in of_type(constraints, "cap"):
        if c["amount_usd"] is not None and c["amount_usd"] <= 0 and matches(c["members"], pair["ad_id"], pair["scope_id"]):
            why.append(f"R7 cap {c['source_id']} is $0")
    if req["objective"] == "net_value":
        if eff is None:
            why.append("R11 no contribution value")
        elif eff <= 0:
            why.append("R11 contribution does not cover spend")
    return why


# ---------------------------------------------------------------- options
def _projection_rounding(constraints):
    p = of_type(constraints, "projection")
    return p[0]["rounding"] if p else None


def _pair_options(req, constraints, rows) -> list[dict]:
    units = {(c["members"]["ads"][0], c["members"]["scopes"][0]): c for c in of_type(constraints, "booking_unit")}
    order = sorted([e for e in rows if e["pair"]["eligible"] and not e["excluded_because"]],
                   key=lambda e: (-e["efficiency"], -(e["pair"]["outcomes"] or 0),
                                  natural_key(e["pair"]["ad_id"]), natural_key(e["pair"]["scope_id"])))
    opts = []
    for rank, e in enumerate(order):
        p = e["pair"]
        v, _ = value_for(req, constraints, p["ad_id"], p["scope_id"])
        leg = {"ad_id": p["ad_id"], "scope_id": p["scope_id"], "rate": p["outcomes"] / p["spend_usd"], "value": v,
               "outcomes": None, "fixed": False, "sec_num": None, "sec_den": None}
        unit = units.get((p["ad_id"], p["scope_id"]))
        if unit:
            leg["amount_usd"] = unit["price_usd"]
            opts.append({"id": f"{p['ad_id']}@{p['scope_id']}", "kind": "all_or_nothing", "rank": rank, "legs": [leg],
                         "source_id": unit["source_id"]})
        else:
            opts.append({"id": f"{p['ad_id']}@{p['scope_id']}", "kind": "divisible", "rank": rank, "legs": [leg]})
    return opts


def _supplied_options(req, constraints, rows) -> tuple[list[dict], list[dict]]:
    """Question-supplied fixed options replace the historical pairs as the
    bookable set. Each leg must sit in an eligible scope and pass leg gates."""
    leg_gates = [g for g in of_type(constraints, "metric_gate") if g["scope"] == "leg" and g["role"] == "question"]
    req_gate = next(g for g in of_type(constraints, "metric_gate") if g["role"] == "request")
    if req_gate["scope"] == "leg":
        leg_gates = [req_gate] + leg_gates
    eligible = {(e["pair"]["ad_id"], e["pair"]["scope_id"]) for e in rows if e["pair"]["eligible"]}
    opts, rejected = [], []
    sup = of_type(constraints, "option")
    density = lambda c: -sum(l["outcomes"] for l in c["legs"]) / sum(l["amount_usd"] for l in c["legs"])  # noqa: E731
    for rank, c in enumerate(sorted(sup, key=density)):
        legs, why = [], []
        for l in c["legs"]:
            if (l["ad_id"], l["scope_id"]) not in eligible:
                why.append(f"leg {l['ad_id']}@{l['scope_id']} has no eligible delivery history")
            for g in leg_gates:
                if g["unit"] != "percent" or g["metric"] != req["secondary_metric"]:
                    continue
                if l["sec_den"] is None:
                    why.append(f"leg {l['ad_id']} has no projected {g['metric']} counts")
                elif not meets(100.0 * l["sec_num"] / l["sec_den"], g["op"], g["threshold"]):
                    why.append(f"leg {l['ad_id']} projected {g['metric']} {100.0 * l['sec_num'] / l['sec_den']:.2f}% "
                               f"fails {g['op']} {g['threshold']:g}")
            v, _ = value_for(req, constraints, l["ad_id"], l["scope_id"])
            legs.append({**l, "rate": l["outcomes"] / l["amount_usd"], "value": v, "fixed": True})
        opt = {"id": c["label"], "kind": "all_or_nothing", "rank": rank, "legs": legs, "excludes": c["excludes"],
               "source_id": c["source_id"]}
        if why:
            rejected.append({**opt, "excluded_because": why})
        else:
            opts.append(opt)
    return opts, rejected


def allocate(req: dict, evidence: dict, constraints: list[dict]) -> dict:
    rules = {"R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8"}
    rows = []
    for pair in evidence["pairs"]:
        prim = primary_metric(req, constraints, pair)
        sec = secondary_metric(req, constraints, pair)
        eff = efficiency(req, constraints, pair)
        why = fundability(req, constraints, pair, prim, sec, eff)
        rows.append({"pair": pair, "primary": prim, "secondary": sec, "excluded_because": why, "efficiency": eff})
        if "worst_case_value" in sec:
            rules.add("R13")
    types = {c["type"] for c in constraints}
    rules |= {r for t, r in (("evidence_threshold", "R9"), ("booking_unit", "R12"), ("cardinality", "R12"),
                             ("projection", "R15"), ("option", "R15")) if t in types}
    if any(c["type"] == "cap" and c["kind"] == "named_cap" for c in constraints):
        rules.add("R10")
    if req["objective"] == "net_value":
        rules.add("R11")
    if any(c["type"] == "metric_gate" and c["role"] == "question" for c in constraints):
        rules.add("R14")
    if any(c["type"] == "creative_gate" for c in constraints):
        rules.add("R16")

    rejected = []
    if of_type(constraints, "option"):
        options, rejected = _supplied_options(req, constraints, rows)
    else:
        options = _pair_options(req, constraints, rows)
    caps = [c for c in of_type(constraints, "cap") if c["amount_usd"] is not None]
    cards = of_type(constraints, "cardinality")
    plan_gates = [g for g in of_type(constraints, "metric_gate") if g["scope"] == "plan"]
    goal = "priority" if req["objective"] == "cost_per_outcome" else "total"
    objective = "net" if req["objective"] == "net_value" else "count"
    result = solve(options, caps, cards, plan_gates, req["budget_usd"], goal, objective, _projection_rounding(constraints))

    merged: dict = {}
    for a in result["allocations"]:  # legs landing on the same (ad, scope) become one allocation
        k = (a["ad_id"], a["scope_id"])
        if k in merged:
            merged[k]["amount_usd"] = round(merged[k]["amount_usd"] + a["amount_usd"], 2)
        else:
            merged[k] = dict(a)
    return {
        "metric_rows": rows,
        "options": options,
        "rejected_options": rejected,
        "ranking": [{"option_id": o["id"], "rank": o["rank"], "kind": o["kind"]} for o in sorted(options, key=lambda o: o["rank"])],
        "allocations": list(merged.values()),
        "fill_steps": result["steps"],
        "search": result["search"],
        "goal": goal,
        "unallocated_usd": result["unallocated_usd"],
        "rules_applied": sorted(rules, key=lambda r: int(r[1:])),
    }
