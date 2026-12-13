"""One request end to end:

question text -> statements -> number audit -> fallback reader (cache only)
-> typed constraints from request, ad-limit notes and question -> validation
-> evidence at the cutoff -> metrics, fundability, solver -> output row + trace.
"""
from __future__ import annotations

from . import constraints as C
from .answers import answer_facts, scope_labels
from .audit import audit_question, audit_rationale
from .data import Dataset
from .evidence import gather
from .fallback_reader import read_unexplained
from .policy import allocate
from .render import build_row, compose_rationale, judgement_flags, test_budget
from .statements import read_asks, read_question


def _regions(scopes: list[dict]) -> dict:
    """Region name -> the single eligible scope with that region (ambiguous names are left out)."""
    by: dict = {}
    for s in scopes:
        if s["eligible"] and s["region"]:
            by.setdefault(s["region"], []).append(s["scope_id"])
    return {r: ids[0] for r, ids in by.items() if len(ids) == 1}


def validation_context(ds: Dataset, req: dict, vocab: dict) -> dict:
    return {
        "case_id": req["case_id"],
        "campaign_ads": {a for a, row in ds.ads.items() if row["campaign_id"] == req["campaign_id"]},
        "case_scope_ids": {s["scope_id"] for s in ds.scopes_by_case.get(req["case_id"], [])},
        "delivery_ids": set(ds.delivery_by_id),
        "metrics": set(vocab["metrics"]),
    }


def build_constraints(ds: Dataset, req: dict) -> tuple[list[dict], dict, dict]:
    """Return (valid constraints, reading report, evidence)."""
    scopes = ds.scopes_by_case.get(req["case_id"], [])
    vocab = C.case_vocabulary(ds, req)
    all_regions = sorted({s["region"] for s in scopes if s["region"]}, key=len, reverse=True)
    statements = read_question(req["question"], req["as_of"], all_regions)
    audit = audit_question(ds, req, statements)
    cached, pending = read_unexplained(audit["sentences"], req["case_id"])
    q_cons, problems, gate_mods = C.from_question(req, statements, vocab, _regions(scopes))

    refs = [c["delivery_id"] for c in q_cons if c["type"] == "reference"]
    evidence = gather(ds, req, refs)
    cons = C.from_request(req, scopes)
    for g in cons:
        if g["type"] == "metric_gate" and g["role"] == "request":
            g.update(gate_mods)
    for p in evidence["pairs"]:
        if p["ad_limit"] and p["eligible"]:
            cons += C.from_limit({**p["ad_limit"], "scope_id": p["scope_id"], "ad_id": p["ad_id"]}, p["ad_limit"])
    cons += q_cons + cached

    ctx = validation_context(ds, req, vocab)
    valid, dropped = [], []
    for c in cons:
        if c["type"] == "set_aside":
            continue
        bad = C.validate(c, ctx)
        (dropped if bad else valid).append({**c, "problems": bad} if bad else c)
    reading = {
        "statements": statements,
        "number_audit": audit,
        "needs_model_reading": pending,
        "cached_constraints": len(cached),
        "problems": problems,
        "dropped": dropped,
        "set_aside": [c for c in cons if c["type"] == "set_aside"],
        "vocabulary": vocab,
    }
    return valid, reading, evidence


def _decide(req: dict, cons: list[dict], reading: dict, evidence: dict) -> dict:
    """The code layer's decision, facts and rationale for one set of constraints."""
    decision = allocate(req, evidence, cons)
    tb = test_budget(cons, decision)
    asks = read_asks(req["question"])
    facts = answer_facts(req, cons, evidence, decision, tb, asks)
    text, coverage = compose_rationale(req, asks, facts)
    reading["asks"] = asks
    reading["ask_coverage"] = coverage
    audit = audit_rationale(text, facts, req, scope_labels(evidence["scopes"]), decision["allocations"])
    return {"decision": decision, "test_budget": tb, "asks": asks, "facts": facts, "rationale": text, "audit": audit,
            "row": build_row(req, cons, evidence, decision, text)}


def plan_request(ds: Dataset, req: dict) -> tuple[dict, dict]:
    """Return (output row, trace) for one request.

    The code layer decides first. The judgement layer (``judge``) then reviews it;
    a creative condition it finds clearly broken goes back as a constraint and the
    code decides again. Accepted judgement items are merged into the row last.
    """
    from judge import apply as J
    cons, reading, evidence = build_constraints(ds, req)
    stage = _decide(req, cons, reading, evidence)
    labels = scope_labels(evidence["scopes"])
    judgement = J.run(ds, req, evidence, stage, labels)
    gates = [g for g in J.creative_gates(judgement) if not C.validate(g, validation_context(ds, req, reading["vocabulary"]))]
    code_allocations = stage["decision"]["allocations"]
    if gates:
        cons = cons + gates
        stage = _decide(req, cons, reading, evidence)
    judgement["creative_gates"] = gates
    judgement["allocation_changed"] = bool(gates) and stage["decision"]["allocations"] != code_allocations
    row = J.merge(stage["row"], judgement, stage["test_budget"], gated=bool(gates))
    decision, tb, facts, rationale_audit = stage["decision"], stage["test_budget"], stage["facts"], stage["audit"]
    trace = {
        "case_id": req["case_id"],
        "schema_version": C.SCHEMA_VERSION,
        "request": {k: req[k] for k in ("campaign_id", "question", "as_of", "decision_deadline", "budget_usd", "objective",
                                         "success_event", "outcome_value_usd", "incentive_cost_usd", "secondary_metric",
                                         "secondary_operator", "secondary_limit_pct")},
        "reading": {k: v for k, v in reading.items() if k != "statements"} | {
            "statements": [{k: v for k, v in st.items() if k not in ("phrase",)} for st in reading["statements"]]},
        "constraints": cons,
        "evidence": {k: evidence[k] for k in ("brief", "scopes", "undelivered_limits", "comparisons", "video_segments", "references")},
        "metric_rows": [
            {"ad_id": e["pair"]["ad_id"], "scope_id": e["pair"]["scope_id"], "eligible": e["pair"]["eligible"],
             "delivery_ids": e["pair"]["delivery_ids"], "spend_usd": e["pair"]["spend_usd"], "outcomes": e["pair"]["outcomes"],
             "outcome_report_ids": e["pair"]["outcome_report_ids"], "sec_report_ids": e["pair"]["sec_report_ids"],
             "hidden_by_cutoff": e["pair"]["hidden_report_ids"], "funnel": e["pair"]["funnel"],
             "ad_limit": e["pair"]["ad_limit"], "ad_limits_set_aside": e["pair"]["ad_limits_set_aside"],
             "primary": e["primary"], "secondary": e["secondary"], "efficiency": e["efficiency"],
             "excluded_because": e["excluded_because"]}
            for e in decision["metric_rows"]
        ],
        "decision": {k: decision[k] for k in ("goal", "ranking", "options", "rejected_options", "fill_steps", "search",
                                               "allocations", "unallocated_usd", "rules_applied")},
        "test_budget": tb,
        "answer_facts": facts,
        "rationale_audit": rationale_audit,
        "needs_judgement": judgement_flags(req, cons, evidence, decision, reading),
        "judgement": J.summary(judgement) | {"creative_gates": gates, "allocation_changed": judgement["allocation_changed"],
                                             "code_only_allocations": code_allocations if gates else None},
        "code_rationale": stage["rationale"],
        "output_row": row,
    }
    return row, trace
