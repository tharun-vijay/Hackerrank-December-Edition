"""One allocator for every booking situation.

Inputs are bookable *options*. A historical (ad, scope) pair is a divisible
option with one leg; an all-or-nothing ad limit is an option with a fixed
amount; a question-supplied booking is an option with fixed legs and projected
counts. Constraints are generic: caps over any member set, cardinality limits,
mutual exclusions, plan-level gates on combined projected counts, and budget.

Goals:
  priority  cost-per-outcome clients: walk options in efficiency order and take
            each one as far as every constraint allows (gold-verified rule).
  total     count and net-value clients: choose the set of discrete options that
            maximises the expected objective, then fill divisible options in
            order. Ties: less spend, then fewer discrete options, then rank.
"""
from __future__ import annotations

import math
from itertools import combinations

from .bounds import meets

INF = float("inf")
EPS = 1e-9


def matches(members: dict, ad_id: str, scope_id: str) -> bool:
    ads, scopes = members.get("ads"), members.get("scopes")
    return (ads is None or ad_id in ads) and (scopes is None or scope_id in scopes)


def leg_objective(leg: dict, amount: float, objective: str, rounding: str | None) -> float:
    outcomes = leg["outcomes"] if leg.get("outcomes") is not None and leg.get("fixed") else amount * leg["rate"]
    if rounding == "floor":
        outcomes = math.floor(outcomes + EPS)
    elif rounding == "ceil":
        outcomes = math.ceil(outcomes - EPS)
    if objective == "net":
        return outcomes * leg["value"] - amount
    return outcomes


class _State:
    def __init__(self, budget, caps):
        self.rem = budget
        self.used = [0.0] * len(caps)
        self.chosen: list[str] = []
        self.kinds: list[str] = []
        self.counts = [0, 0]  # sum sec_num, sum sec_den of chosen legs with projected counts
        self.missing_counts = False
        self.allocs: list[dict] = []
        self.steps: list[dict] = []


def _rooms(leg, st: _State, caps) -> dict:
    rooms = {"budget": st.rem}
    for i, c in enumerate(caps):
        if matches(c["members"], leg["ad_id"], leg["scope_id"]):
            rooms[f"{c['kind']}:{c['source_id']}"] = c["amount_usd"] - st.used[i]
    return rooms


def _card_ok(opt, st: _State, cards) -> str | None:
    for c in cards:
        if c["unit_kind"] == "booking" and len(st.chosen) + 1 > c["max"]:
            return f"at most {c['max']} booking(s)"
        if c["unit_kind"] == "all_or_nothing" and opt["kind"] == "all_or_nothing" and \
                sum(1 for k in st.kinds if k == "all_or_nothing") + 1 > c["max"]:
            return f"at most {c['max']} all-or-nothing booking(s)"
    return None


def _plan_gates_ok(opt, st: _State, gates) -> str | None:
    if not gates:
        return None
    num, den, missing = st.counts[0], st.counts[1], st.missing_counts
    for leg in opt["legs"]:
        if leg.get("sec_den") is None:
            missing = True
        else:
            num += leg["sec_num"]
            den += leg["sec_den"]
    if missing or not den:
        return "plan gate needs projected counts for every booked leg"
    for g in gates:
        rate = 100.0 * num / den
        if not meets(rate, g["op"], g["threshold"]):
            return f"combined {g['metric']} {rate:.2f}% fails {g['op']} {g['threshold']:g}"
    return None


def _final_gates(st: _State, gates) -> str | None:
    """Plan-level gates on the combined projected counts of the whole plan."""
    if not gates or not st.chosen:
        return None
    if st.missing_counts or not st.counts[1]:
        return "plan gate needs projected counts for every booked leg"
    rate = 100.0 * st.counts[0] / st.counts[1]
    for g in gates:
        if not meets(rate, g["op"], g["threshold"]):
            return f"combined {g['metric']} {rate:.2f}% fails {g['op']} {g['threshold']:g}"
    return None


def _book(opt, st: _State, caps, amounts):
    for leg, amt in zip(opt["legs"], amounts):
        for i, c in enumerate(caps):
            if matches(c["members"], leg["ad_id"], leg["scope_id"]):
                st.used[i] += amt
        st.rem = round(st.rem - amt, 2)
        st.allocs.append({"ad_id": leg["ad_id"], "scope_id": leg["scope_id"], "amount_usd": round(amt, 2), "option_id": opt["id"]})
        if leg.get("sec_den") is None:
            st.missing_counts = True
        else:
            st.counts[0] += leg["sec_num"]
            st.counts[1] += leg["sec_den"]
    st.chosen.append(opt["id"])
    st.kinds.append(opt["kind"])


def _try(opt, st: _State, caps, cards, gates, allowed) -> None:
    step = {"option_id": opt["id"], "kind": opt["kind"], "amount_usd": 0.0}
    if opt["kind"] == "all_or_nothing" and allowed is not None and opt["id"] not in allowed:
        step["binding"] = "not in the chosen set"
        st.steps.append(step)
        return
    blocked = next((x for x in st.chosen if x in opt.get("excludes", [])), None)
    why = (f"excluded by {blocked}" if blocked else None) or _card_ok(opt, st, cards)
    if why:
        step["binding"] = why
        st.steps.append(step)
        return
    if opt["kind"] == "all_or_nothing":
        need = [leg["amount_usd"] for leg in opt["legs"]]
        rooms_all = []
        short = []
        # check every leg against every cap, counting legs of this option that share a cap
        trial_used = list(st.used)
        for leg, amt in zip(opt["legs"], need):
            rooms = {"budget": st.rem - sum(need)}
            for i, c in enumerate(caps):
                if matches(c["members"], leg["ad_id"], leg["scope_id"]):
                    trial_used[i] += amt
                    rooms[f"{c['kind']}:{c['source_id']}"] = c["amount_usd"] - trial_used[i]
            rooms_all.append(rooms)
            short += [k for k, v in rooms.items() if v < -EPS]
        step["room_after"] = [{k: (None if v == INF else round(v, 2)) for k, v in r.items()} for r in rooms_all]
        gate_why = _plan_gates_ok(opt, st, gates)
        if short or gate_why:
            step["binding"] = ("does not fit " + ",".join(sorted(set(short)))) if short else gate_why
            st.steps.append(step)
            return
        _book(opt, st, caps, need)
        step.update(amount_usd=round(sum(need), 2), binding="all-or-nothing booking")
        st.steps.append(step)
        return
    leg = opt["legs"][0]
    rooms = _rooms(leg, st, caps)
    amt = max(0.0, min(rooms.values()))
    step["room"] = {k: (None if v == INF else round(v, 2)) for k, v in rooms.items()}
    step["binding"] = min(rooms, key=rooms.get)
    if amt > EPS:
        if gates and _plan_gates_ok(opt, st, gates):
            step["binding"] = _plan_gates_ok(opt, st, gates)
            st.steps.append(step)
            return
        _book(opt, st, caps, [amt])
        step["amount_usd"] = round(amt, 2)
    st.steps.append(step)


def solve(options: list[dict], caps: list[dict], cards: list[dict], gates: list[dict], budget: float,
          goal: str, objective: str, rounding: str | None) -> dict:
    order = sorted(options, key=lambda o: o["rank"])
    if goal == "priority":
        st = _State(budget, caps)
        for opt in order:
            _try(opt, st, caps, cards, gates, None)
        return {"allocations": st.allocs, "steps": st.steps, "unallocated_usd": round(st.rem, 2), "search": None}

    booking_limit = min([c["max"] for c in cards if c["unit_kind"] == "booking"], default=None)
    choosable = [o for o in order if o["kind"] == "all_or_nothing" or booking_limit is not None]
    max_k = len(choosable) if booking_limit is None else min(booking_limit, len(choosable))
    best, search = None, []
    for k in range(max_k + 1):
        for subset in combinations(choosable, k):
            ids = {o["id"] for o in subset}
            if any(x in ids for o in subset for x in o.get("excludes", [])):
                continue
            st = _State(budget, caps)
            for opt in subset:
                _try(opt, st, caps, cards, [], ids)
            if set(st.chosen) != ids:
                continue  # a chosen option did not fit
            for opt in order:
                if opt not in choosable:
                    _try(opt, st, caps, cards, [], ids)
            gate_why = _final_gates(st, gates)
            if gate_why:
                search.append({"options": sorted(ids), "rejected": gate_why})
                continue
            score = 0.0
            for a in st.allocs:
                opt = next(o for o in options if o["id"] == a["option_id"])
                leg = next(l for l in opt["legs"] if l["ad_id"] == a["ad_id"] and l["scope_id"] == a["scope_id"])
                score += leg_objective(leg, a["amount_usd"], objective, rounding)
            spend = round(sum(a["amount_usd"] for a in st.allocs), 2)
            key = (-round(score, 6), spend, k, [o["rank"] for o in subset])
            search.append({"options": sorted(ids), "expected_objective": round(score, 2), "spend_usd": spend})
            if best is None or key < best[0]:
                best = (key, st)
    st = best[1]
    return {"allocations": st.allocs, "steps": st.steps, "unallocated_usd": round(st.rem, 2), "search": search}
