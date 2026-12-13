"""Typed constraints, one validity rule, and a validator for every constraint.

Constraint types (JSON-serialisable dicts, ``type`` field):
  cap                {members: {ads|None, scopes|None}, amount_usd, kind}
  booking_unit       {members: {ads, scopes}, mode: all_or_nothing, price_usd}
  cardinality        {unit_kind: booking|all_or_nothing|per_option, max}
  evidence_threshold {field, op, n}
  metric_gate        {metric, op, threshold, unit, scope: leg|plan, mode: point|worst_case|settled, role}
  value_term         {members, value_usd, deduct_incentive}
  projection         {rounding: floor|ceil}
  test_term          {per_arm_usd?, one_time_fee_usd?, deadline?}
  supplement         {cohort_size, resolved, unresolved, observed, max_per_unresolved}
  option             {label, legs: [{ad_id, scope_id, amount_usd, outcomes, sec_num, sec_den}], excludes: [labels]}
  reference          {delivery_id}
  test_condition     {ad_id, condition}
Every constraint also carries source_id, source_text, effective_on, reported_on
and ``numbers``: the values it took from its source text (checked by validate).
"""
from __future__ import annotations

from collections import defaultdict

from .evidence import natural_key
from .vocab import numbers_in, resolve_phrase, tokens

SCHEMA_VERSION = 1


# ---------------------------------------------------------------- validity
def latest_effective(items: list[dict], as_of: str, subject_key) -> tuple[dict, list[dict]]:
    """One rule for every dated fact: per subject, the latest statement that is
    reported and effective by ``as_of`` wins; the rest are set aside with why."""
    groups: dict = defaultdict(list)
    for it in items:
        groups[subject_key(it)].append(it)
    chosen, set_aside = {}, []
    for subj, rows in groups.items():
        live = [r for r in rows if (r.get("reported_on") or "") <= as_of and (r.get("effective_on") or "") <= as_of]
        best = max(live, key=lambda r: (r.get("effective_on") or "", r.get("reported_on") or "", natural_key(r.get("source_id") or ""))) if live else None
        if best is not None:
            chosen[subj] = best
        for r in rows:
            if r is best:
                continue
            if (r.get("reported_on") or "") > as_of:
                why = "reported after as_of"
            elif (r.get("effective_on") or "") > as_of:
                why = "not effective until " + r["effective_on"]
            else:
                why = "superseded by " + (best.get("source_id") or "a later statement")
            set_aside.append({**r, "why": why})
    return chosen, set_aside


# ---------------------------------------------------------------- vocabulary
def case_vocabulary(ds, req: dict) -> dict:
    metrics, events = set(), set()
    for s in ds.scopes_by_case.get(req["case_id"], []):
        for d in ds.deliveries_by_scope.get(s["scope_id"], []):
            metrics |= {r["metric"] for r in ds.secondary_by_delivery.get(d["delivery_id"], [])}
            events |= {r["event"] for r in ds.outcomes_by_delivery.get(d["delivery_id"], [])}
    return {"metrics": sorted(metrics), "events": sorted(events)}


def _resolve_metric(phrase: str, req: dict, vocab: dict) -> tuple[str | None, list[str]]:
    name, cands = resolve_phrase(phrase, vocab["metrics"])
    if name is None and len(vocab["metrics"]) == 1:
        return vocab["metrics"][0], vocab["metrics"]
    if name is None and req["secondary_metric"] in cands:
        return req["secondary_metric"], cands  # tie that includes the request metric: the sentence restates it
    return name, cands


# ---------------------------------------------------------------- building
def _base(type_, source_id, source_text="", numbers=(), effective_on=None, reported_on=None, **kw) -> dict:
    return {"type": type_, "source_id": source_id, "source_text": source_text, "numbers": list(numbers),
            "effective_on": effective_on, "reported_on": reported_on, **kw}


def from_request(req: dict, scopes: list[dict]) -> list[dict]:
    cid = req["case_id"]
    out = [_base("metric_gate", cid, metric=req["secondary_metric"], op=req["secondary_operator"],
                 threshold=req["secondary_limit_pct"], unit="percent", scope="leg", mode="point", role="request")]
    for s in scopes:
        if s["eligible"] and s["max_spend_usd"] is not None:
            out.append(_base("cap", s["scope_id"], members={"ads": None, "scopes": [s["scope_id"]]},
                             amount_usd=s["max_spend_usd"], kind="scope_cap"))
    if req.get("outcome_value_usd") is not None:
        out.append(_base("value_term", cid, members={"ads": None, "scopes": None}, value_usd=req["outcome_value_usd"],
                         deduct_incentive=True))
    return out


def from_limit(limit: dict, facts: dict) -> list[dict]:
    """Constraints carried by the applicable ad-limit note of one (scope, ad)."""
    members = {"ads": [limit["ad_id"]], "scopes": [limit["scope_id"]]}
    common = dict(source_text=limit["reason"], effective_on=limit["effective_on"], reported_on=limit["reported_on"])
    out = [_base("cap", limit["limit_id"], members=members, amount_usd=limit["max_spend_usd"], kind="ad_limit", **common)]
    if facts.get("all_or_nothing"):
        out.append(_base("booking_unit", limit["limit_id"], members=members, mode="all_or_nothing",
                         price_usd=limit["max_spend_usd"], **common))
    if "value_usd" in facts:
        out.append(_base("value_term", limit["limit_id"], members=members, value_usd=facts["value_usd"],
                         deduct_incentive=not facts.get("after_incentive", False), numbers=[facts["value_usd"]], **common))
    test = {k: facts[k] for k in ("per_arm_usd", "one_time_fee_usd") if k in facts}
    if test:
        out.append(_base("test_term", limit["limit_id"], numbers=list(test.values()), **test, **common))
    return out


def from_question(req: dict, statements: list[dict], vocab: dict, regions: dict) -> tuple[list[dict], list[str], dict]:
    """Turn question statements into constraints.

    Returns (constraints, problems, request-gate modifiers). ``regions`` maps a
    region name to the one eligible case scope with that region.
    """
    cid, as_of = req["case_id"], req["as_of"]
    out, problems = [], []
    by_kind = defaultdict(list)
    for st in statements:
        by_kind[st["kind"]].append(st)

    for st in by_kind["reference"]:
        out.append(_base("reference", cid, st["source_text"], delivery_id=st["delivery_id"]))
    for st in by_kind["evidence_threshold"]:
        out.append(_base("evidence_threshold", cid, st["source_text"], [st["n"]], field=st["field"], op=st["op"], n=st["n"]))
    for st in by_kind["test_condition"]:
        out.append(_base("test_condition", cid, st["source_text"], ad_id=st["ad_id"], condition=st["condition"]))

    # gates: a sentence that restates the request limit adjusts its scope/mode;
    # any other threshold is an extra gate on the resolved metric.
    req_gate_mods = {}
    for st in by_kind["gate"]:
        metric, cands = (req["secondary_metric"], [req["secondary_metric"]]) if st["unit"] == "percent" and st["threshold"] == req["secondary_limit_pct"] \
            else _resolve_metric(st["phrase"], req, vocab)
        op = st["op"] or req["secondary_operator"]
        restates = metric == req["secondary_metric"] and st["unit"] == "percent" and op == req["secondary_operator"] \
            and abs(st["threshold"] - req["secondary_limit_pct"]) < 1e-9
        if restates:
            if st["scope"] == "plan":
                req_gate_mods["scope"] = "plan"
            if st["mode"] == "worst_case":
                req_gate_mods["mode"] = "worst_case"
            continue
        if metric is None:
            problems.append(f"gate phrase could not be resolved to one metric (candidates {cands}): {st['source_text']}")
            continue
        out.append(_base("metric_gate", cid, st["source_text"], [st["threshold"]], metric=metric, op=op,
                         threshold=st["threshold"], unit=st["unit"], scope=st["scope"] or "leg", mode=st["mode"], role="question"))

    for st in by_kind["cardinality"]:
        out.append(_base("cardinality", cid, st["source_text"], [st["max"]] if st["spans"] else [], unit_kind=st["unit_kind"], max=st["max"]))

    # caps over a named set of ads with dated amounts
    if by_kind["cap_members"]:
        ads = sorted({a for st in by_kind["cap_members"] for a in st["ads"]}, key=natural_key)
        dated = [{**st, "source_id": cid, "reported_on": st["effective_on"]} for st in by_kind["dated_cap"]]
        chosen, aside = latest_effective(dated, as_of, lambda r: r["subject"])
        for subj, st in chosen.items():
            out.append(_base("cap", cid, st["source_text"], [st["amount_usd"]], effective_on=st["effective_on"],
                             members={"ads": ads, "scopes": None}, amount_usd=st["amount_usd"], kind="named_cap"))
        for st in aside:
            out.append(_base("set_aside", cid, st["source_text"], why=st["why"], amount_usd=st["amount_usd"]))
    elif by_kind["dated_cap"]:
        problems.append("dated cap amount without the ads it covers")

    terms = [{**st, "source_id": cid, "reported_on": st["effective_on"] or as_of} for st in by_kind["value_term"]]
    chosen, aside = latest_effective(terms, as_of, lambda r: r["ad_id"])
    for ad, st in chosen.items():
        out.append(_base("value_term", cid, st["source_text"], [st["value_usd"]], effective_on=st["effective_on"],
                         members={"ads": [ad], "scopes": None}, value_usd=st["value_usd"], deduct_incentive=not st["after_incentive"]))
    for st in aside:
        out.append(_base("set_aside", cid, st["source_text"], why=st["why"], value_usd=st["value_usd"]))

    test = {}
    for st in by_kind["test_term"]:
        for k in ("per_arm_usd", "one_time_fee_usd", "deadline"):
            if k in st:
                test[k] = st[k]
    if test:
        out.append(_base("test_term", cid, " ".join(st["source_text"] for st in by_kind["test_term"]),
                         [v for k, v in test.items() if k != "deadline"], **test))
    for st in by_kind["projection"]:
        out.append(_base("projection", cid, st["source_text"], rounding=st["rounding"]))

    if by_kind["cohort"]:
        sup = {}
        for st in by_kind["cohort"]:
            for k in ("cohort_size", "resolved", "unresolved", "observed", "max_per_unresolved"):
                if k in st:
                    if k in sup and sup[k] != st[k]:
                        problems.append(f"cohort statements disagree on {k}: {sup[k]} vs {st[k]}")
                    sup[k] = st[k]
        text = " ".join(dict.fromkeys(st["source_text"] for st in by_kind["cohort"]))
        out.append(_base("supplement", cid, text, [v for v in sup.values()], **sup))

    # question-supplied booking options
    counts = by_kind["option_counts"]
    overlaps = by_kind["option_overlap"]
    labels = [st["label"] for st in by_kind["option"]]
    for st in by_kind["option"]:
        extra = next((c for c in counts if tokens(c["label"]) <= tokens(st["label"])), None)
        legs, nums = [], []
        for leg in st["legs"]:
            scope_id = regions.get(leg["region"])
            if scope_id is None:
                problems.append(f"option {st['label']!r}: no single eligible scope for region {leg['region']!r}")
            sec_num, sec_den = leg["sec_num"], leg["sec_den"]
            if extra and sec_den is None:
                m = next((x for x in extra["legs"] if x["region"] == leg["region"]), None)
                if m:
                    sec_num, sec_den = m["sec_num"], m["sec_den"]
            legs.append({"ad_id": leg["ad_id"], "scope_id": scope_id, "region": leg["region"], "amount_usd": leg["amount_usd"],
                         "outcomes": leg["outcomes"], "sec_num": sec_num, "sec_den": sec_den})
            nums += [x for x in (leg["amount_usd"], leg["outcomes"], sec_num, sec_den) if x is not None]
        excludes = []
        for ov in overlaps:
            if tokens(ov["label"]) <= tokens(st["label"]):
                for o in by_kind["option"]:
                    if o["label"] != st["label"] and (ov["with_kind"] != "standalone" or len(o["legs"]) == 1):
                        excludes.append(o["label"])
        src_text = st["source_text"] + (" " + extra["source_text"] if extra else "")
        out.append(_base("option", cid, src_text, nums, label=st["label"], legs=legs, excludes=excludes))
    # exclusions are symmetric
    opts = {c["label"]: c for c in out if c["type"] == "option"}
    for c in list(opts.values()):
        for other in c["excludes"]:
            if c["label"] not in opts[other]["excludes"]:
                opts[other]["excludes"].append(c["label"])

    return out, problems, req_gate_mods


# ---------------------------------------------------------------- validation
def validate(c: dict, ctx: dict) -> list[str]:
    """Problems with one constraint; a constraint with problems is never enforced.

    ctx: case_id, campaign_ads, case_scope_ids, delivery_ids (all known), metrics.
    """
    bad = []
    if c.get("numbers") and c.get("source_text"):
        stated = numbers_in(c["source_text"])
        for v in c["numbers"]:
            if v is not None and float(v) not in stated:
                bad.append(f"number {v} does not appear in its source text")
    mem = c.get("members") or {}
    for ad in mem.get("ads") or []:
        if ad not in ctx["campaign_ads"]:
            bad.append(f"{ad} is not an ad of this campaign")
    for sid in mem.get("scopes") or []:
        if sid not in ctx["case_scope_ids"]:
            bad.append(f"{sid} is not a scope of {ctx['case_id']}")
    if c["type"] == "option":
        for leg in c["legs"]:
            if leg["ad_id"] not in ctx["campaign_ads"]:
                bad.append(f"option leg {leg['ad_id']} is not an ad of this campaign")
            if leg["scope_id"] not in ctx["case_scope_ids"]:
                bad.append(f"option leg scope {leg['scope_id']} is not a scope of {ctx['case_id']}")
    if c["type"] == "reference" and c["delivery_id"] not in ctx["delivery_ids"]:
        bad.append(f"{c['delivery_id']} does not exist")
    if c["type"] in ("test_condition",) and c["ad_id"] not in ctx["campaign_ads"]:
        bad.append(f"{c['ad_id']} is not an ad of this campaign")
    if c["type"] == "metric_gate" and c["metric"] not in ctx["metrics"]:
        bad.append(f"metric {c['metric']} is not reported for this case")
    for k in ("effective_on", "reported_on", "deadline"):
        v = c.get(k)
        if v is not None and not (len(v) == 10 and v[4] == "-" and v[7] == "-"):
            bad.append(f"{k} {v!r} is not an ISO date")
    return bad
