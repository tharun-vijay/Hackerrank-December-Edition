"""Run the judgement layer for one case and fold its validated items into the plan.

Order: packet -> cached or live call -> validation -> creative gates (which go back
to the code allocator as constraints) -> creative recommendations, proposed tests,
extra citations and an optional rationale rewrite.
"""
from __future__ import annotations

import json

from planner.render_util import dumps

from . import client
from .packet import build, needs_judgement
from .prompt import PROMPT_VERSION, SYSTEM
from .schema import SCHEMA
from .validate import Context, reference_of, validate


def run(ds, req: dict, evidence: dict, stage: dict, labels: dict) -> dict:
    """Ask for (or read) the model's judgement on the code decision in ``stage``."""
    reasons = needs_judgement(stage["asks"], evidence, stage["decision"], stage["test_budget"])
    rec = {"needed_for": reasons, "status": "not_needed", "model": client.model_id(), "prompt_version": PROMPT_VERSION}
    if not reasons or client.mode() == "off":
        if reasons:
            rec["status"] = "off"
        return rec
    text, media, index = build(ds, req, stage["asks"], stage["facts"], evidence, stage["decision"], stage["rationale"],
                               stage["test_budget"], labels)
    key = client.cache_key(client.model_id(), PROMPT_VERSION, text)
    content = [{"type": "text", "text": "Case packet (JSON):\n" + text}] + media + [
        {"type": "text", "text": "Return your judgement for this case in the required JSON format."}]
    from .guard import input_flags
    rec.update(key=key, shown=index["shown"], injection_flags=input_flags(text))
    try:
        resp = client.call(req["case_id"], key, SYSTEM, content, SCHEMA, PROMPT_VERSION)
    except RuntimeError as exc:
        rec["status"] = str(exc)
        return rec
    except Exception as exc:  # noqa: BLE001 - an API failure leaves the code-only plan in place
        rec["status"] = "error"
        rec["error"] = f"{type(exc).__name__}: {exc}"[:300]
        return rec
    rec.update(status="cached" if resp["from_cache"] else "called", usage=resp["usage"], stop_reason=resp["stop_reason"])
    if resp.get("error") or resp.get("output") is None:
        rec["status"] = "unusable"
        rec["error"] = resp.get("error")
        return rec
    ctx = Context(ds, req, text, index, stage["facts"], stage["rationale"], stage["test_budget"], labels,
                  stage["decision"]["allocations"])
    accepted, rejected = validate(resp["output"], ctx)
    rec.update(raw=resp["output"], accepted=accepted, rejected=rejected, conditions=ctx.conditions)
    return rec


def creative_gates(rec: dict) -> list[dict]:
    """Constraints for placements whose creative clearly fails its limit note's condition."""
    out = []
    for v in (rec.get("accepted") or {}).get("creative_condition_verdicts", []):
        if v["verdict"] != "fails":
            continue
        pl = rec["conditions"][(v["limit_id"], v["ad_id"])]
        out.append({"type": "creative_gate", "source_id": v["limit_id"], "source_text": pl["ad_limit"]["note"], "numbers": [],
                    "effective_on": None, "reported_on": None, "members": {"ads": [v["ad_id"]], "scopes": [pl["scope_id"]]},
                    "quoted_condition": v["quoted_condition"], "observed": v["observed"], "reader": "model"})
    return out


def merge(row: dict, rec: dict, test_budget: dict | None, gated: bool) -> dict:
    """Add the accepted judgement to an output row built by the code layer."""
    acc = rec.get("accepted")
    if not acc:
        return row
    row = dict(row)
    recs = []
    for r in acc["creative_recommendations"]:
        item = {"ad_variant_id": r["ad_variant_id"], "element": r["element"]}
        ref = reference_of(r)
        if ref:
            item["reference"] = ref
        item["proposed_change"] = r["proposed_change"]
        item["reason"] = r["reason"]
        if r["source_id"]:
            item["source_id"] = r["source_id"]
        recs.append(item)
    row["creative_recommendations_json"] = dumps(recs)
    comps = json.loads(row["comparisons_json"])
    for t in acc["proposed_tests"]:
        item = {"status": "proposed", "comparison_id": None, "arms": t["arms"], "varied": t["varied"],
                "held_fixed": t["held_fixed"], "decision_rule": t["decision_rule"]}
        if test_budget and test_budget.get("estimated_cost_usd") is not None:  # cost and timing come from code
            item["estimated_cost_usd"] = test_budget["estimated_cost_usd"]
            item["available_for_test_usd"] = test_budget["available_for_test_usd"]
            item["fits_budget"] = test_budget["fits_budget"]
            if test_budget.get("result_deadline"):
                item["result_deadline"] = test_budget["result_deadline"]
        comps.append(item)
    row["comparisons_json"] = dumps(comps)
    refs = json.loads(row["evidence_refs_json"])
    seen = {r["source_id"] for r in refs}
    for r in acc["creative_recommendations"]:
        if r["source_id"] and r["source_id"] not in seen:
            seen.add(r["source_id"])
            refs.append({"source_id": r["source_id"], "detail": f"Supports the {r['element']} recommendation"
                         + (f" for {r['ad_variant_id']}" if r["ad_variant_id"] else "")})
    for v in acc["creative_condition_verdicts"]:
        if v["limit_id"] not in seen:
            seen.add(v["limit_id"])
            refs.append({"source_id": v["limit_id"], "detail": f"Creative condition for {v['ad_id']}: {v['verdict']}"})
    for r in acc["reference_verdicts"]:
        for ref in refs:
            if ref["source_id"] == r["delivery_id"]:
                ref["detail"] += f"; {'usable' if r['usable_as_benchmark'] else 'not usable'} as a benchmark: {r['why']}"
    row["evidence_refs_json"] = dumps(refs)
    if acc["rationale_addition"] and not gated:
        row["rationale"] = row["rationale"].rstrip() + " " + acc["rationale_addition"]
    return row


def summary(rec: dict) -> dict:
    """What the trace keeps about the judgement step."""
    keep = {k: rec[k] for k in ("needed_for", "status", "model", "prompt_version", "key", "shown", "usage", "stop_reason", "error", "injection_flags")
            if k in rec}
    if "accepted" in rec:
        keep["accepted"] = rec["accepted"]
        keep["rejected"] = rec["rejected"]
        keep["raw"] = rec["raw"]
    return keep
