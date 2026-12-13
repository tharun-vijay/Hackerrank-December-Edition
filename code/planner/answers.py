"""Answer facts: every statement the rationale may make, computed by code.

A fact is a short sentence plus the numbers, dates and records behind it, and
the ask types it answers (see ``statements.ASK_TYPES``). Facts are computed for
every request whether or not they are asked for; the composer in ``render.py``
picks which ones to say. A later model rewrite may only use numbers and dates
that appear in these facts (checked by ``audit.audit_rationale``).
"""
from __future__ import annotations

import re
from datetime import date

from .bounds import headroom, meets, stressed_rate
from .provenance import strongest_exclusions
from .render_util import money, num
from .vocab import numbers_in

ID_RX = re.compile(r"\b[\w-]+_\d+\b")
MD_RX = re.compile(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) (\d{1,2})\b")
MON = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


def md(iso: str) -> str:
    return f"{MON[int(iso[5:7]) - 1]} {int(iso[8:10])}"


def days_between(a: str, b: str) -> int:
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def pct(x) -> str:
    return f"{num(x)}%"


def human(metric: str) -> str:
    return metric.replace("_", " ")


def numbers_of(text: str) -> list[float]:
    return sorted(numbers_in(MD_RX.sub(" ", ID_RX.sub(" ", text))))


def fact(kind, types, text, subject=None, sources=(), dates=(), priority=5) -> dict:
    return {"kind": kind, "types": list(types), "subject": subject, "text": text, "numbers": numbers_of(text),
            "dates": sorted(set(dates)), "sources": [s for s in sources if s], "priority": priority}


def limit_phrase(req: dict) -> str:
    word = "limit" if req["secondary_operator"] == "<=" else ("floor" if req["secondary_operator"] == ">=" else "requirement")
    return f"the {num(req['secondary_limit_pct'])}% {re.sub(r'\s*rate$', '', human(req['secondary_metric']))} {word}"


def when_phrase(day: str, deadline: str) -> str:
    gap = days_between(deadline, day)
    if gap == 0:
        return f"on the {md(deadline)} deadline"
    n = abs(gap)
    return f"{n} day{'s' if n != 1 else ''} {'after' if gap > 0 else 'before'} the {md(deadline)} deadline"


# ---------------------------------------------------------------- labels
def scope_labels(scopes: list[dict]) -> dict:
    """A name per scope that tells scopes sharing a region apart."""
    by_region: dict = {}
    for s in scopes:
        by_region.setdefault(s["region"], []).append(s)
    out = {}
    for region, group in by_region.items():
        for s in group:
            if len(group) == 1:
                out[s["scope_id"]] = region
                continue
            others = [o for o in group if o is not s]
            if any(bool(o["eligible"]) != bool(s["eligible"]) for o in others) and \
                    sum(1 for o in group if bool(o["eligible"]) == bool(s["eligible"])) == 1:
                out[s["scope_id"]] = region if s["eligible"] else f"the ineligible {region} scope"
            elif any(o["audience"] != s["audience"] for o in others):
                out[s["scope_id"]] = f"{region} ({s['audience']})"
            elif any(o["channel"] != s["channel"] for o in others):
                out[s["scope_id"]] = f"{region} ({s['channel']})"
            else:
                out[s["scope_id"]] = f"{region} ({s['scope_id']})"
    return out


# ---------------------------------------------------------------- phrases
def eff_phrase(req: dict, e: dict) -> str:
    p = e["pair"]
    if req["objective"] == "cost_per_outcome":
        return f"{money(p['spend_usd'] / p['outcomes'])} per outcome"
    if req["objective"] == "net_value":
        return f"{money(e['efficiency'])} net per $1 of spend"
    return f"{num(100.0 * p['outcomes'] / p['spend_usd'])} outcomes per $100"


def result_phrase(req: dict, e: dict) -> str:
    p = e["pair"]
    if req["objective"] == "cost_per_outcome":
        return f"{money(p['spend_usd'] / p['outcomes'])} per outcome over {p['outcomes']}"
    if req["objective"] == "net_value":
        return f"{money(e['primary']['value'])} net from {p['outcomes']} outcomes"
    return f"{p['outcomes']} outcomes on {money(p['spend_usd'])}"


def sec_short(e: dict) -> str:
    p, s = e["pair"], e["secondary"]
    if p["sec_status"] == "confirmed":
        return f"{p['sec_numerator']} of {p['sec_denominator']}, {pct(p['sec_rate_pct'])}"
    if "worst_case_value" in s:
        return f"at worst {pct(s['worst_case_value'])}"
    return p["sec_status"]


def reason_phrase(req: dict, e: dict, labels: dict) -> str:
    p = e["pair"]
    r = e["excluded_because"][0]
    name = human(req["secondary_metric"])
    if "not eligible" in r:
        return "that scope is not eligible"
    if r.startswith("R5 secondary") and "fails" in r:
        return f"it fails {limit_phrase(req)} at {p['sec_numerator']} of {p['sec_denominator']} ({pct(p['sec_rate_pct'])})"
    if r.startswith("R5 secondary"):
        if p.get("sec_settles_on"):
            return f"its report lands {md(p['sec_settles_on'])}, {when_phrase(p['sec_settles_on'], req['decision_deadline'])}"
        return f"its {name} report is {p['sec_status']}"
    if r.startswith("R5 primary"):
        return "its outcome report is not settled"
    if r.startswith("R5 zero"):
        return "it has no qualifying outcomes"
    if r.startswith("R7"):
        src = r.split()[2]
        return f"{labels.get(src, src)} has no spend room ($0 cap)" if src in labels else "its ad limit is $0"
    if r.startswith("R9"):
        return r.split(" ", 1)[1]
    if r.startswith("R16"):
        return "its creative does not meet the condition in " + r.split()[-1]
    if r.startswith("R14"):
        return r.split(" ", 1)[1].replace("_", " ")
    if r.startswith("R11"):
        return "its contribution does not cover its spend"
    if r.startswith("R2 peer"):
        return "it is a peer ad"
    return r.split(" ", 1)[1]


# ---------------------------------------------------------------- facts
def answer_facts(req: dict, constraints: list[dict], evidence: dict, decision: dict, test_budget: dict | None,
                 asks: list[dict] | None = None) -> list[dict]:
    labels = scope_labels(evidence["scopes"])
    rows = {(e["pair"]["ad_id"], e["pair"]["scope_id"]): e for e in decision["metric_rows"]}
    allocs = decision["allocations"]
    supplied = any("@" not in o["id"] for o in decision["options"] + decision.get("rejected_options", []))
    op, lim = req["secondary_operator"], req["secondary_limit_pct"]
    mname = human(req["secondary_metric"])
    facts: list[dict] = []
    funded_rows = [rows[(a["ad_id"], a["scope_id"])] for a in allocs if (a["ad_id"], a["scope_id"]) in rows]

    # ---- decision
    if supplied:
        facts += _supplied_facts(req, constraints, decision, labels)
    elif allocs:
        for a in allocs:
            e = rows[(a["ad_id"], a["scope_id"])]
            facts.append(fact("decision", ["allocation", "value"],
                              f"{a['ad_id']} in {labels[a['scope_id']]} with {money(a['amount_usd'])} ({result_phrase(req, e)}; {sec_short(e)})",
                              subject=[a["ad_id"], a["scope_id"]], sources=e["pair"]["outcome_report_ids"] + e["pair"]["sec_report_ids"],
                              priority=1))
    if not allocs and not supplied:
        classes = {e["excluded_because"][0].split()[0] + (" pending" if "pending" in e["excluded_because"][0] else "")
                   for e in decision["metric_rows"] if e["pair"]["eligible"] and e["excluded_because"]}
        why = {"R11": "no booking returns positive net value", "R5": f"no placement has a settled result that meets {limit_phrase(req)}",
               "R5 pending": "every candidate is still waiting on a report", "R7": "no placement has spend room",
               "R9": "no placement has enough confirmed outcomes", "R14": "no placement passes the extra check"}
        if classes and classes <= {"R5", "R5 pending"}:
            classes = {"R5"}
        reason = why[classes.pop()] if len(classes) == 1 and next(iter(classes)) in why else "no eligible placement passes every check"
        text = "No budget is left to allocate" if req["budget_usd"] == 0 else f"Hold the {money(req['budget_usd'])}: {reason}"
        facts.append(fact("decision", ["allocation"], text, priority=1))

    # ---- committed today and unallocated
    committed = round(sum(a["amount_usd"] for a in allocs), 2)
    facts.append(fact("commit", ["timing", "allocation"], f"{money(committed)} can be committed today", priority=6))
    if decision["unallocated_usd"] > 0 and allocs and not supplied:
        facts.append(fact("unallocated", ["spare_room", "allocation"],
                          f"{money(decision['unallocated_usd'])} stays unallocated: no other passing placement has room", priority=3))

    # ---- combined and planned counts (history-based plans)
    if not supplied and funded_rows:
        rounding = next((c["rounding"] for c in constraints if c["type"] == "projection"), None)
        exp = []
        for a in allocs:
            e = rows[(a["ad_id"], a["scope_id"])]
            x = a["amount_usd"] * e["pair"]["outcomes"] / e["pair"]["spend_usd"]
            exp.append((a, int(x + 1e-9) if rounding == "floor" else x))
        total = sum(x for _, x in exp)
        facts.append(fact("planned", ["planned_counts"], "At historical rates the plan expects about "
                          + (f"{num(total)} outcomes" if len(exp) == 1 else
                             f"{num(total)} outcomes (" + ", ".join(f"{num(x)} from {a['ad_id']} in {labels[a['scope_id']]}" for a, x in exp) + ")"),
                          priority=4))
        if len(funded_rows) > 1:
            so = sum(e["pair"]["outcomes"] for e in funded_rows)
            sp = sum(e["pair"]["spend_usd"] for e in funded_rows)
            conf = [e for e in funded_rows if e["pair"]["sec_status"] == "confirmed"]
            txt = f"Together the funded placements had {so} outcomes on {money(sp)}"
            if len(conf) == len(funded_rows):
                n_ = sum(e["pair"]["sec_numerator"] for e in conf)
                d_ = sum(e["pair"]["sec_denominator"] for e in conf)
                txt += f" and {n_} of {d_} combined ({pct(100.0 * n_ / d_)})"
            facts.append(fact("combined", ["planned_counts"], txt, priority=3.5))

    # ---- cushion, bounds and stress per funded placement
    values = {e["primary"].get("value_per_outcome_usd") for e in funded_rows}
    for e in funded_rows:
        p, s = e["pair"], e["secondary"]
        where = f"{p['ad_id']} in {labels[p['scope_id']]}"
        subj = [p["ad_id"], p["scope_id"]]
        if p["sec_status"] == "confirmed":
            gap = abs(lim - p["sec_rate_pct"])
            h = headroom(p["sec_numerator"], p["sec_denominator"], op, lim)
            facts.append(fact("cushion", ["cushion"], f"{where} has {num(gap)} points of room at {pct(p['sec_rate_pct'])}"
                              + (f" and can absorb {h} more" if h >= 1 else ""), subject=subj, sources=p["sec_report_ids"], priority=4))
            after = stressed_rate(p["sec_numerator"], p["sec_denominator"], 1, op)
            noun = re.sub(r"\s*rate$", "", mname)
            ords = ["One", "A second", "A third", "A fourth", "A fifth", "A sixth", "A seventh", "An eighth", "A ninth", "A tenth"]
            lead = (ords[p["sec_numerator"]] if p["sec_numerator"] < len(ords) else "One more") if op == "<=" else "One fewer"
            facts.append(fact("stress", ["stress"], f"{lead} {noun} would put {where} at {pct(after)}, "
                              + ("still within" if meets(after, op, lim) else ("above" if op == "<=" else "below")) + f" the {num(lim)}% {'limit' if op == '<=' else 'floor'}",
                              subject=subj, sources=p["sec_report_ids"], priority=3 if h == 0 else 4))
        if req["objective"] == "net_value" and len(values) > 1 and e["primary"].get("value_per_outcome_usd") is not None:
            facts.append(fact("stress", ["stress", "value"], f"each reversed outcome for {where} costs {money(e['primary']['value_per_outcome_usd'])}",
                              subject=subj, priority=4))
    # interval bounds wherever a supplied cohort bounds a pending rate, funded or not
    for e in decision["metric_rows"]:
        p, s = e["pair"], e["secondary"]
        if "worst_case_value" not in s or not p["eligible"]:
            continue
        sup = next(c for c in constraints if c["type"] == "supplement")
        worst_n = sup["observed"] + sup["unresolved"] * sup.get("max_per_unresolved", 1)
        h = headroom(worst_n if op == "<=" else sup["observed"], sup["cohort_size"], op, lim)
        tail = f"and can absorb {h} more in the worst case" if h >= 0 else "so it fails in the worst case"
        facts.append(fact("bounds", ["bounds", "cushion"], f"{p['ad_id']} in {labels[p['scope_id']]} ranges from {pct(s['best_case_value'])} at best "
                          f"to {pct(s['worst_case_value'])} at worst against the {num(lim)}% limit, {tail}",
                          subject=[p["ad_id"], p["scope_id"]], sources=[sup["source_id"]], priority=2))

    # projections for fixed-price bookings, funded or not
    from .render import projection_rows
    for (ad, sid), prs in projection_rows(req, constraints, decision).items():
        for pr in prs:
            if "@" not in pr["option"]:
                continue
            txt = f"Reserving {ad} in {labels[sid]} at {money(pr['amount_usd'])} projects {pr['projected_outcomes']} outcomes"
            if "net_value_usd" in pr:
                txt += f" and {money(pr['net_value_usd'])} net"
            facts.append(fact("projection", ["planned_counts", "value", "allocation"], txt, subject=[ad, sid], priority=2.2))

    # placements one adverse event from failing: one combined stress fact
    edge = [f for f in facts if f["kind"] == "stress" and f["priority"] == 3 and "value" not in f["types"]]
    if len(edge) > 1 and all(("above" in f["text"]) or ("below" in f["text"]) for f in edge):
        lead = edge[0]["text"].split(" would put ")[0]
        if all(f["text"].split(" would put ")[0] == lead for f in edge):
            tail = edge[0]["text"].rsplit(", ", 1)[1]
            spots = [f["text"].split(" would put ")[1].rsplit(", ", 1)[0] for f in edge]
            rates = {sp.rsplit(" at ", 1)[1] for sp in spots}
            for f in edge:  # kept in the trace as detail; the combined fact is the one to say
                f["priority"], f["kind"], f["types"] = 9, "stress_detail", []
            if len(rates) == 1:
                who = "either placement" if len(edge) == 2 else "each placement"
                body = f"{who} at {rates.pop()}"
            else:
                parts = [f"{f['subject'][0]} at {sp.rsplit(' at ', 1)[1]}" for f, sp in zip(edge, spots)]
                body = ", ".join(parts[:-1]) + " and " + parts[-1]
            facts.append(fact("stress", ["stress"], f"{lead} would put {body}, {tail}",
                              sources=[x for f in edge for x in f["sources"]], priority=2.4))
    elif len(edge) == 1:
        edge[0]["priority"] = 2.4
    if req["objective"] == "net_value" and len(values) == 1 and None not in values and funded_rows:
        v = values.pop()
        facts.append(fact("stress", ["stress", "value"], ("Each funded placement has" if len(funded_rows) > 1 else "The placement has")
                          + f" {money(v)} at stake per reversed outcome", priority=3))

    # ---- spare room and binding caps
    caps = {f"{c['kind']}:{c['source_id']}": c for c in constraints if c["type"] == "cap"}
    cap_word = {"scope_cap": "market cap", "ad_limit": "ad limit", "named_cap": "shared cap"}
    for step in decision["fill_steps"]:
        if not step.get("amount_usd") or step["kind"] != "divisible":
            continue
        ad, sid = step["option_id"].split("@")
        room = {k: v for k, v in (step.get("room") or {}).items() if k != "budget" and v is not None}
        b = step.get("binding") or ""
        if b in caps:
            c = caps[b]
            facts.append(fact("spare", ["spare_room"], f"{ad} in {labels[sid]} fills its {money(c['amount_usd'])} {cap_word.get(c['kind'], 'cap')}",
                              subject=[ad, sid], sources=[c["source_id"]], priority=4))
        elif room:
            left = round(min(room.values()) - step["amount_usd"], 2)
            if left > 0:
                facts.append(fact("spare", ["spare_room"], f"{labels[sid]} could take {money(left)} more for {ad}", subject=[ad, sid], priority=4))
    for s in evidence["scopes"]:
        if s["eligible"] and s["max_spend_usd"] == 0:
            facts.append(fact("no_room", ["blockers", "spare_room"], f"{labels[s['scope_id']]} has no spend room ($0 cap)",
                              subject=[None, s["scope_id"]], sources=[s["scope_id"]], priority=3))

    # ---- order: the ranking of every placement that passes the checks
    if not supplied:
        ranked = [rows[tuple(o["option_id"].split("@"))] for o in decision["ranking"] if "@" in o["option_id"]
                  and tuple(o["option_id"].split("@")) in rows]
        if len(ranked) > 1:
            lead = "Book in this order: " if len(allocs) > 1 else "Ranked among the passing placements: "
            facts.append(fact("order", ["order"], lead + ", then ".join(
                f"{e['pair']['ad_id']} in {labels[e['pair']['scope_id']]} ({eff_phrase(req, e)})" for e in ranked[:4]), priority=4))
        elif ranked:
            e = ranked[0]
            facts.append(fact("order", ["order"], f"Only {e['pair']['ad_id']} in {labels[e['pair']['scope_id']]} passes every check, "
                              f"so it ranks first at {eff_phrase(req, e)}", subject=[e["pair"]["ad_id"], e["pair"]["scope_id"]], priority=4))

    # ---- alternatives: what the plan passed over, and why
    best_by_label = {}
    for e in funded_rows:
        r = labels[e["pair"]["scope_id"]].replace("the ineligible ", "").replace(" scope", "")
        if r not in best_by_label or (e["efficiency"] or 0) > (best_by_label[r]["efficiency"] or 0):
            best_by_label[r] = e
    top = max(funded_rows, key=lambda e: e["efficiency"] or 0) if funded_rows else None
    volume_leader = max((e["pair"]["outcomes"] or 0 for e in decision["metric_rows"]), default=0)
    no_room = {s["scope_id"] for s in evidence["scopes"] if s["eligible"] and s["max_spend_usd"] == 0}
    for e in strongest_exclusions(decision):
        p = e["pair"]
        if p["scope_id"] in no_room:
            continue  # the scope-level fact says it once
        label = labels[p["scope_id"]]
        region = label.replace("the ineligible ", "").replace(" scope", "")
        ref = best_by_label.get(region) or top
        reason = e["excluded_because"][0]
        pending = reason.startswith("R5 secondary") and "fails" not in reason
        ineligible = "not eligible" in reason
        better = e["efficiency"] is not None and ref is not None and e["efficiency"] > (ref["efficiency"] or 0)
        bigger = ref is not None and (p["outcomes"] or 0) > ref["pair"]["outcomes"]
        where = f"{p['ad_id']} in {label}"
        if ineligible:
            text = (f"{p['ad_id']}'s {p['outcomes']} outcomes came from {label}" if label.startswith("the ineligible")
                    else f"{where} had {p['outcomes']} outcomes, but that scope is not eligible")
            prio = 2.5 if (p["outcomes"] or 0) >= volume_leader else 5
        else:
            cost = req["objective"] == "cost_per_outcome"
            if e["efficiency"] is not None and cost and better:
                lead = f"{where} is cheaper ({money(p['spend_usd'] / p['outcomes'])} versus {money(ref['pair']['spend_usd'] / ref['pair']['outcomes'])} per outcome)"
            elif e["efficiency"] is not None and cost and pending:
                lead = f"{where} would cost {eff_phrase(req, e)} even if it clears"
            elif e["efficiency"] is not None and cost:
                lead = f"{where} would cost {eff_phrase(req, e)} over {p['outcomes']}"
            elif e["efficiency"] is not None:
                lead = f"{where} had {result_phrase(req, e)}"
            elif p["outcomes"]:
                lead = f"{where} had {p['outcomes']} outcomes"
            else:
                lead = where
            r = reason_phrase(req, e, labels).replace(f"fails {limit_phrase(req)} at", "fails the limit at")
            text = f"{lead}, but {r}" if lead != where else f"{where} is held back: {r}"
            prio = 2 if (better or bigger or top is None) else (3 if pending else 5)
        dates = [p["sec_settles_on"], req["decision_deadline"]] if p.get("sec_settles_on") and pending else []
        facts.append(fact("alternative", ["blockers"], text, subject=[p["ad_id"], p["scope_id"]],
                          sources=p["delivery_ids"] + p["sec_report_ids"], dates=dates, priority=prio))

    # ---- timing: pending reports that could still matter, grouped by scope and date
    deadline = req["decision_deadline"]
    pend: dict = {}
    for e in decision["metric_rows"]:
        p = e["pair"]
        if p["eligible"] and p["sec_status"] != "confirmed" and p.get("sec_settles_on") and (p["outcomes"] or 0) > 0 \
                and p["scope_id"] not in no_room:
            pend.setdefault((p["scope_id"], p["sec_settles_on"]), []).append(p)
    for (sid, d), ps in sorted(pend.items(), key=lambda kv: kv[0][1]):
        ads = " and ".join(x["ad_id"] for x in ps) if len(ps) <= 2 else f"{len(ps)} ads"
        facts.append(fact("timing", ["timing", "blockers"], f"The {mname} report for {ads} in {labels[sid]} lands {md(d)}, {when_phrase(d, deadline)}",
                          subject=[ps[0]["ad_id"], sid], sources=[r for x in ps for r in x["sec_report_ids"]], dates=[d, deadline], priority=3))

    # ---- test feasibility
    if test_budget and test_budget.get("estimated_cost_usd") is not None:
        tb = test_budget
        arms = f"two {money(tb['media_per_arm_usd'])} test arms" + (f" plus a {money(tb['one_time_fee_usd'])} fee" if tb["one_time_fee_usd"] else "")
        if tb["fits_budget"]:
            txt = (f"The {money(tb['available_for_test_usd'])} left covers {arms} ({money(tb['estimated_cost_usd'])}) with "
                   f"{money(tb['available_for_test_usd'] - tb['estimated_cost_usd'])} to spare")
        else:
            txt = (f"The test is deferred: {arms} cost {money(tb['estimated_cost_usd'])}, "
                   f"{money(tb['estimated_cost_usd'] - tb['available_for_test_usd'])} more than the {money(tb['available_for_test_usd'])} left")
        dates = []
        if tb.get("result_deadline"):
            txt += f", and results are due {md(tb['result_deadline'])}"
            dates.append(tb["result_deadline"])
        facts.append(fact("test", ["test_feasibility"], txt, sources=tb.get("sources", []), dates=dates, priority=2))

    # ---- completed comparisons
    for comp in evidence["comparisons"]:
        if not comp["visible"]:
            continue
        bits = []
        for a in comp["arms"][:2]:
            r = f"{'/'.join(a['ad_ids'])} had {a['outcomes']} outcomes on {money(a['spend_usd'])}" if a["outcomes"] is not None else f"{'/'.join(a['ad_ids'])} is pending"
            if a["sec_status"] == "confirmed":
                r += f" ({a['sec_numerator']} of {a['sec_denominator']} {mname})"
            bits.append(r)
        facts.append(fact("comparison", ["comparison_result"], f"In completed test {comp['comparison_id']}, " + " versus ".join(bits),
                          sources=[comp["comparison_id"]], priority=4))

    # ---- creative support from video segments
    for did, segs in evidence.get("video_segments", {}).items():
        segs = [s for s in segs if s["playbacks_at_start"]]
        if len(segs) < 2:
            continue
        rate = lambda s: 100.0 * (s["cta_clicks"] or 0) / s["playbacks_at_start"]  # noqa: E731
        best = max(segs, key=rate)
        first = min(segs, key=lambda s: s["segment_start_ms"])
        if best is first:
            continue
        facts.append(fact("segment", ["creative"], f"In {did}, the {num(best['segment_start_ms'] / 1000)}-{num(best['segment_end_ms'] / 1000)}s "
                          f"segment drew {best['cta_clicks']} CTA clicks from {best['playbacks_at_start']} starts ({num(rate(best))} per 100), "
                          f"versus {num(rate(first))} in the opening", sources=[best["segment_report_id"], first["segment_report_id"]], priority=5))
    creative_ask = any(t in ("creative", "test_design") for a in asks for t in a["types"]) if asks else False
    for f in facts:
        if f["kind"] == "segment" and creative_ask:
            f["priority"] = 3
    return facts


def _supplied_facts(req: dict, constraints: list[dict], decision: dict, labels: dict) -> list[dict]:
    """Chosen and losing question-supplied options with their planned counts."""
    opts = {o["id"]: o for o in decision["options"] + decision.get("rejected_options", [])}
    chosen = list(dict.fromkeys(a["option_id"] for a in decision["allocations"]))
    mname = human(req["secondary_metric"])
    out = []

    def counts(ids):
        legs = [l for i in ids for l in opts[i]["legs"]]
        return (sum(l["outcomes"] for l in legs), sum(l["amount_usd"] for l in legs),
                sum(l["sec_num"] or 0 for l in legs), sum(l["sec_den"] or 0 for l in legs))

    if chosen:
        o, spend, n_, d_ = counts(chosen)
        txt = f"Book {' and '.join(chosen)}: {num(o)} planned outcomes for {money(spend)}"
        if d_:
            txt += f", with {n_} of {d_} {mname} combined ({pct(100.0 * n_ / d_)}) against the {num(req['secondary_limit_pct'])}% limit"
        out.append(fact("planned", ["allocation", "planned_counts"], txt, subject=None, sources=[opts[chosen[0]]["source_id"]], priority=1))
        if decision["unallocated_usd"] > 0:
            out.append(fact("unallocated", ["spare_room", "allocation"], f"{money(decision['unallocated_usd'])} stays unallocated because no "
                            "remaining option fits", priority=3))
    else:
        out.append(fact("decision", ["allocation"], f"Book none of the supplied options and hold the {money(req['budget_usd'])}", priority=1))
    for entry in decision.get("search") or []:
        ids = entry["options"]
        if not ids or sorted(ids) == sorted(chosen):
            continue
        o, spend, n_, d_ = counts(ids)
        name = " and ".join(ids)
        if "rejected" in entry:
            txt = f"{name} alone would run {pct(100.0 * n_ / d_)} {mname} combined, failing the limit" if d_ else f"{name} fails the plan limit"
        else:
            txt = f"{name} would plan only {num(o)} outcomes for {money(spend)}"
        out.append(fact("option_lost", ["planned_counts", "blockers"], txt, priority=2))
    gates = [g for g in constraints if g["type"] == "metric_gate" and g["scope"] == "leg" and g["unit"] == "percent"
             and g["metric"] == req["secondary_metric"]]
    for r in decision.get("rejected_options", []):
        bits = []
        for l in r["legs"]:
            if not l.get("sec_den"):
                bits.append(f"{l['ad_id']} has no projected {mname} counts")
                continue
            rate = 100.0 * l["sec_num"] / l["sec_den"]
            failed = [g for g in gates if not meets(rate, g["op"], g["threshold"])]
            if failed:
                g = failed[0]
                bits.append(f"{l['ad_id']} in {labels.get(l['scope_id'], l['region'])} projects {l['sec_num']} of {l['sec_den']} "
                            f"({pct(rate)}), {'above' if g['op'] == '<=' else 'below'} the {num(g['threshold'])}% per-market limit")
        if bits:
            out.append(fact("option_lost", ["planned_counts", "blockers"], f"{r['id']} is out: " + "; ".join(bits), priority=2))
    return out
