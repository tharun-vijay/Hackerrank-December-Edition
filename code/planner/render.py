"""Turn evidence and decisions into the eight output.csv columns and a trace.

Deterministic columns: allocations, unallocated budget, decision metrics,
evidence references and analyzed A/B comparisons. Creative recommendations and
proposed tests need judgement and stay ``[]`` until the model layer exists; the
trace carries the facts (test costs, segments, limit notes) it will need.
"""
from __future__ import annotations

import math
import re

from .evidence import natural_key
from .provenance import citations
from .render_util import dumps, money, num  # noqa: F401  (re-exported)

COLUMNS = ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
           "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"]


# ---------------------------------------------------------------- columns
def allocations_json(decision: dict) -> list[dict]:
    return [{"ad_variant_id": a["ad_id"], "scope": {"scope_id": a["scope_id"]}, "allocation_usd": num(a["amount_usd"])}
            for a in decision["allocations"]]


def _round(x, rounding):
    if rounding == "floor":
        return math.floor(x + 1e-9)
    if rounding == "ceil":
        return math.ceil(x - 1e-9)
    return num(x)


def projection_rows(req: dict, constraints: list[dict], decision: dict) -> dict:
    """Projected results for fixed-amount options, keyed by (ad, scope)."""
    from .policy import value_for
    rounding = next((c["rounding"] for c in constraints if c["type"] == "projection"), None)
    out: dict = {}
    # every eligible fixed-price booking gets a projection, funded or not
    units = {(c["members"]["ads"][0], c["members"]["scopes"][0]): c for c in constraints if c["type"] == "booking_unit"}
    seen = set()
    for e in decision["metric_rows"]:
        p = e["pair"]
        unit = units.get((p["ad_id"], p["scope_id"]))
        if unit is None or not p["eligible"] or p["outcome_status"] != "confirmed" or not p["spend_usd"]:
            continue
        amt = unit["price_usd"]
        outcomes = _round(amt * p["outcomes"] / p["spend_usd"], rounding)
        pr = {"option": f"{p['ad_id']}@{p['scope_id']}", "amount_usd": num(amt), "projected_outcomes": outcomes, "status": "projected"}
        v, _src = value_for(req, constraints, p["ad_id"], p["scope_id"])
        if req["objective"] == "net_value" and v is not None:
            pr["value_per_outcome_usd"] = num(v)
            pr["net_value_usd"] = num(outcomes * v - amt)
        out.setdefault((p["ad_id"], p["scope_id"]), []).append(pr)
        seen.add(pr["option"])
    for o in decision["options"] + decision.get("rejected_options", []):
        if o["kind"] != "all_or_nothing" or o["id"] in seen:
            continue
        for leg in o["legs"]:
            amt = leg["amount_usd"]
            outcomes = leg["outcomes"] if leg.get("fixed") else _round(amt * leg["rate"], rounding)
            pr = {"option": o["id"], "amount_usd": num(amt), "projected_outcomes": outcomes, "status": "projected"}
            if req["objective"] == "net_value" and leg.get("value") is not None:
                pr["value_per_outcome_usd"] = num(leg["value"])
                pr["net_value_usd"] = num(outcomes * leg["value"] - amt)
            if leg.get("sec_den"):
                pr["projected_secondary"] = {"numerator": leg["sec_num"], "denominator": leg["sec_den"],
                                             "value": num(100.0 * leg["sec_num"] / leg["sec_den"]), "unit": "percent"}
            out.setdefault((leg["ad_id"], leg["scope_id"]), []).append(pr)
    return out


def metrics_json(decision: dict, projections: dict | None = None) -> list[dict]:
    projections = projections or {}
    out = []
    for e in decision["metric_rows"]:
        p = e["pair"]
        if not p["eligible"]:
            continue
        prim = {k: e["primary"][k] for k in ("name", "value", "unit", "status")}
        prim["value"] = num(prim["value"])
        sec = {k: e["secondary"][k] for k in ("name", "value", "unit", "status", "operator", "limit", "meets_limit")}
        sec["value"], sec["limit"] = num(sec["value"]), num(sec["limit"])
        for k in ("best_case_value", "worst_case_value"):
            if k in e["secondary"]:
                sec[k] = num(e["secondary"][k])
        row = {"ad_variant_id": p["ad_id"], "scope": {"scope_id": p["scope_id"]}, "primary": prim, "secondary": sec,
               "spend_usd": num(p["spend_usd"]), "qualifying_outcomes": p["outcomes"]}
        proj = projections.get((p["ad_id"], p["scope_id"]))
        if proj:
            row["projections"] = proj
        out.append(row)
    out.sort(key=lambda r: (natural_key(r["scope"]["scope_id"]), natural_key(r["ad_variant_id"])))
    return out


def _held_fixed(text: str) -> list[str]:
    m = re.search(r"(?:shared|matched conditions were|observed settings:|^Same)\s*(.*?)(?:\.\s|\.$)", text)
    body = m.group(1) if m else ""
    if text.startswith("Same"):
        body = "same " + body
    parts = [x.strip() for x in re.split(r",\s*(?:and\s+)?|\s+and\s+", body) if x.strip()]
    return parts


def _varied(arms: list[dict]) -> list[str]:
    treat = next((a for a in arms if re.search(r"treatment|contains the change|changed", a["changed_element"], re.I)), arms[-1])
    sents = re.split(r"(?<=[.”])\s+(?=[A-Z])", treat["changed_element"])
    picked = [s for s in sents if re.search(r"changed|adds|Added|language from|retains", s)]
    return picked or sents[-1:]


def comparison_finding(req: dict, comp: dict, rows_by_arm: dict) -> str:
    parts = []
    for arm in comp["arms"]:
        prim, sec = rows_by_arm[arm["arm_id"]]
        pv = "pending" if prim["value"] is None else (money(prim["value"]) if prim["unit"] == "USD" else f"{num(prim['value'])}")
        if sec["value"] is None:
            sv = f"{req['secondary_metric']} {sec['status']}"
        else:
            sv = (f"{req['secondary_metric']} {num(sec['value'])}% ({arm['sec_numerator']}/{arm['sec_denominator']}) "
                  f"{'meets' if sec['meets_limit'] else 'misses'} {sec['operator']} {num(sec['limit'])}%")
        parts.append(f"{arm['arm_id']} ({'/'.join(arm['ad_ids'])}, {'+'.join(arm['delivery_ids'])}): {req['objective']} {pv} "
                     f"from {arm['outcomes'] if arm['outcomes'] is not None else 'pending'} outcomes on {money(arm['spend_usd'])}; {sv}.")
    return " ".join(parts)


def comparisons_json(req: dict, evidence: dict, constraints: list[dict]) -> list[dict]:
    from .policy import primary_metric, secondary_metric  # local import avoids a cycle
    out = []
    for comp in evidence["comparisons"]:
        if not comp["visible"]:
            continue
        rows_by_arm = {a["arm_id"]: (primary_metric(req, constraints, a), secondary_metric(req, constraints, a)) for a in comp["arms"]}
        out.append({
            "status": "analyzed",
            "comparison_id": comp["comparison_id"],
            "arms": [a["arm_id"] for a in comp["arms"]],
            "varied": _varied(comp["arms"]),
            "held_fixed": _held_fixed(comp["arms"][0]["held_fixed_text"]),
            "finding": comparison_finding(req, comp, rows_by_arm),
        })
    return out


WORD_LIMIT = 70
PER_TYPE = {"cushion": 3, "stress": 3, "spare_room": 3, "blockers": 3, "timing": 2, "planned_counts": 3,
            "comparison_result": 2, "bounds": 2}


def _sentence(text: str) -> str:
    t = text.strip().rstrip(".")
    if t and t[0].islower() and not re.match(r"[a-z-]+_\d", t):
        t = t[0].upper() + t[1:]
    return t + "."


def compose_rationale(req: dict, asks: list[dict], facts: list[dict]) -> tuple[str, list[dict]]:
    """Decision first, then one answer per code-type ask, then decisive context.

    Returns (rationale, coverage); coverage records for each ask which code
    types a fact answered.
    """
    from .answers import limit_phrase
    ordered = sorted(facts, key=lambda f: f["priority"])
    used: list[dict] = []
    sents: list[str] = []
    said: set = set()

    def say(f):
        sents.append(_sentence(f["text"]))
        used.append(f)
        if f.get("subject"):
            said.add(tuple(f["subject"]))

    def fresh(f):
        return f not in used and not (f["kind"] in ("alternative", "timing", "no_room") and f.get("subject") and tuple(f["subject"]) in said)

    supplied_plan = [f for f in ordered if f["kind"] == "planned" and "allocation" in f["types"]]
    decision = [f for f in ordered if f["kind"] == "decision"]
    if supplied_plan:
        say(supplied_plan[0])
    elif decision and not decision[0]["subject"]:
        say(decision[0])
    elif decision:
        texts = [f["text"] for f in decision]
        body = texts[0] if len(texts) == 1 else ", ".join(texts[:-1]) + " and " + texts[-1]
        tail = ("which is within " if len(texts) == 1 else "all within ") if req["secondary_operator"] == "<=" else             ("which meets " if len(texts) == 1 else "all meeting ")
        sents.append(f"Fund {body}, {tail}{limit_phrase(req)}.")
        for f in decision:
            used.append(f)
            said.add(tuple(f["subject"]))

    coverage = []
    for a in asks:
        cov = {}
        for t in a["code_types"]:
            if any(t in f["types"] for f in used):
                cov[t] = True
                continue
            n = 0
            for f in ordered:
                if n < PER_TYPE.get(t, 1) and t in f["types"] and fresh(f):
                    say(f)
                    n += 1
            cov[t] = n > 0
        coverage.append({"ask": a["source_text"], "code_types": cov, "model_types": a["model_types"]})

    for f in ordered:
        if f["kind"] == "unallocated" and f not in used:
            say(f)

    def words():
        return sum(len(x.split()) for x in sents)

    extras = [f for f in ordered if f["priority"] <= 3 and f["kind"] in ("projection", "alternative", "option_lost", "no_room", "test", "bounds",
                                                                         "stress", "segment")]
    extras += [f for f in ordered if f["kind"] in ("combined", "spare")]
    for f in extras:
        if fresh(f) and words() + len(f["text"].split()) <= WORD_LIMIT:
            say(f)
    for f in used:
        f["used"] = True
    return " ".join(sents), coverage


def build_row(req: dict, constraints: list[dict], evidence: dict, decision: dict, rationale_text: str) -> dict:
    return {
        "case_id": req["case_id"],
        "allocations_json": dumps(allocations_json(decision)),
        "unallocated_budget_usd": str(num(decision["unallocated_usd"])),
        "decision_metrics_json": dumps(metrics_json(decision, projection_rows(req, constraints, decision))),
        "creative_recommendations_json": "[]",
        "comparisons_json": dumps(comparisons_json(req, evidence, constraints)),
        "evidence_refs_json": dumps(citations(req, evidence, decision)),
        "rationale": rationale_text,
    }


def judgement_flags(req: dict, constraints: list[dict], evidence: dict, decision: dict, reading: dict) -> list[str]:
    """Points the code layer cannot settle; the model layer must review them."""
    flags = []
    funded = {(a["ad_id"], a["scope_id"]) for a in decision["allocations"]}
    for p in evidence["pairs"]:
        lim = p.get("ad_limit")
        if lim and lim.get("condition_note") and (p["ad_id"], p["scope_id"]) in funded:
            flags.append(f"limit_condition:{lim['limit_id']}: check the creative meets: {lim['condition_note']}")
        if lim and lim.get("inconsistency"):
            flags.append(f"limit_inconsistency:{lim['limit_id']}: {lim['inconsistency']}")
        if lim and lim.get("temporal_word_conflict"):
            flags.append(f"limit_temporal_conflict:{lim['limit_id']}: {lim['temporal_word_conflict']}")
        if p["pooled"]:
            flags.append(f"pooled:{p['ad_id']}@{p['scope_id']} pools {len(p['delivery_ids'])} deliveries")
        if p["measurement_notes"] and p["eligible"]:
            flags.append(f"measurement_note:{p['ad_id']}@{p['scope_id']}: " + " | ".join(n["text"] for n in p["measurement_notes"]))
    for ref in evidence["references"]:
        flags.append(f"reference_delivery:{ref['delivery_id']}: benchmark comparability needs review")
    for c in constraints:
        if c["type"] == "test_condition":
            flags.append(f"test_condition:{c['ad_id']}: {c['condition']}")
    for st in reading.get("statements", []):
        if st["kind"] == "stress":
            flags.append(f"stress_test: one more {st['event_phrase']}")
    q = req["question"].lower()
    if re.search(r"test|comparison|a/b|experiment", q):
        flags.append("question_asks_for_test_or_comparison")
    if re.search(r"creative|opening|timestamp|image|copy|caption|video|brief", q):
        flags.append("question_asks_about_creative")
    for prob in reading.get("problems", []):
        flags.append("reader_problem: " + prob)
    for d in reading.get("dropped", []):
        flags.append(f"constraint_dropped:{d['type']}: {'; '.join(d['problems'])}")
    for s in reading.get("needs_model_reading", []):
        flags.append("needs_model_reading: " + s)
    for c in reading.get("ask_coverage", []):
        if c["model_types"]:
            flags.append(f"model_ask:{'/'.join(c['model_types'])}: {c['ask']}")
        for t, ok in c["code_types"].items():
            if not ok:
                flags.append(f"unanswered_ask:{t}: {c['ask']}")
        if not c["model_types"] and not c["code_types"]:
            flags.append(f"needs_model_writing: {c['ask']}")
    if any(c["type"] == "test_term" for c in constraints):
        flags.append("test_pricing_available")
    return flags


def test_budget(constraints: list[dict], decision: dict) -> dict | None:
    """Test cost arithmetic from question and limit-note test terms (question wins)."""
    terms = [c for c in constraints if c["type"] == "test_term"]
    if not terms:
        return None
    pick = lambda k: next((c[k] for c in sorted(terms, key=lambda c: c["source_id"].startswith("ad-limit")) if k in c), None)  # noqa: E731
    per_arm, fee, deadline = pick("per_arm_usd"), pick("one_time_fee_usd") or 0.0, pick("deadline")
    if per_arm is None:
        return {"deadline": deadline, "note": "no per-arm price stated"}
    est = 2 * per_arm + fee
    avail = decision["unallocated_usd"]
    return {"media_per_arm_usd": per_arm, "one_time_fee_usd": fee, "estimated_cost_usd": num(est),
            "available_for_test_usd": num(avail), "fits_budget": avail + 1e-9 >= est, "result_deadline": deadline,
            "sources": sorted({c["source_id"] for c in terms})}
