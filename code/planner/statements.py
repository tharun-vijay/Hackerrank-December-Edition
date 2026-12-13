"""One reader for every piece of free text: question sentences, ad-limit notes
and measurement definitions.

The reader does not know about individual cases. It finds entities (ad and
delivery IDs, money, percentages, counts, dates, metric phrases, region names)
and a small set of operator cues, and turns each combination into a typed
statement (see ``constraints.py`` for the constraint types they become). Every
number a statement uses is recorded with its character span, so the number
audit can prove that each number in a question is either explained by the
data or consumed by a statement.
"""
from __future__ import annotations

import re

from .vocab import MONTHS, NUMBER_WORDS, sentences_with_offsets, to_number

MONEY = r"\$(\d+(?:,\d{3})*(?:\.\d+)?)"
DATE = r"(\d{4}-\d{2}-\d{2})"
NUMW = r"(\d+|" + "|".join(NUMBER_WORDS) + r")"
MONTH = r"(" + "|".join(m.capitalize() for m in MONTHS) + r")"
UNIT_NOUNS = {"block": "all_or_nothing", "reservation": "booking", "booking": "booking", "option": "booking",
              "alternative": "booking", "slot": "booking", "placement": "booking"}


def _st(kind: str, source_text: str, spans: list[tuple[int, int]], **fields) -> dict:
    return {"kind": kind, "source_text": source_text.strip(), "spans": spans, **fields}


def _money(x: str) -> float:
    return float(x.replace(",", ""))


def _month_day(month: str, day: str, as_of: str) -> str:
    from datetime import date
    y = int(as_of[:4])
    d = date(y, MONTHS.index(month.lower()) + 1, int(day))
    if d.isoformat() < as_of:
        d = date(y + 1, d.month, d.day)
    return d.isoformat()


# ====================================================================== questions
def read_question(question: str, as_of: str, regions: list[str]) -> list[dict]:
    """Typed statements found in a request's question text."""
    out: list[dict] = []
    sents = sentences_with_offsets(question)
    prev_text = ""
    options: list[dict] = []
    for s0, _s1, s in sents:
        def span(m, g=0):
            return (s0 + m.start(g), s0 + m.end(g))

        low = s.lower()
        # --- reference / benchmark deliveries
        if re.search(r"\b(reference|benchmark)\b", low):
            for m in re.finditer(r"\b(delivery_\d+)\b", s):
                out.append(_st("reference", s, [span(m)], delivery_id=m.group(1)))

        # --- evidence thresholds: "at least N <qualifier> outcomes/orders/..."
        for m in re.finditer(r"\bat least (\d+) (?:[a-z-]+ ){0,2}?(outcomes?|orders?|units?|results?|conversions?|households?)\b", s, re.I):
            out.append(_st("evidence_threshold", s, [span(m, 1)], field="qualifying_outcomes", op=">=", n=int(m.group(1))))

        # --- percentage gates
        for m in re.finditer(r"(\d+(?:\.\d+)?)%", s):
            ctx = low
            if re.search(r"\btop \d+(?:\.\d+)?%|of (?:the|its) (?:image|height|width)", ctx):
                out.append(_st("info", s, [span(m, 1)], note="crop or render percentage"))
                continue
            if re.search(r"at least|at or above|no less than|\bminimum\b|\bfloor\b", ctx):
                op = ">="
            elif re.search(r"at or below|at most|no more than|\bcaps?\b|ceiling|maximum|\blimit\b", ctx):
                op = "<="
            else:
                op = None  # same operator as the request
            scope = "plan" if re.search(r"\bcombined\b", ctx) else ("leg" if re.search(r"every funded market|each (?:funded )?market|per market", ctx) else None)
            mode = "worst_case" if re.search(r"worst-case|worst case", ctx) else "point"
            out.append(_st("gate", s, [span(m, 1)], threshold=float(m.group(1)), op=op, unit="percent",
                           phrase=s, scope=scope, mode=mode))

        # --- zero requirements: "Require zero <event phrase>"
        for m in re.finditer(r"\b(?:require|requires|required|must have|needs?) zero ([a-z][a-z -]*?)(?= in\b| for\b| on\b|[.,;])", s, re.I):
            out.append(_st("gate", s, [], threshold=0.0, op="==", unit="count", phrase=m.group(1), scope="leg", mode="settled"))

        # --- test conditions tied to an ad ("only if ... settled count of zero")
        for m in re.finditer(r"\b(ad_\d+) only if ([^.]*)", s):
            out.append(_st("test_condition", s, [], ad_id=m.group(1), condition=m.group(2).strip()))

        # --- cardinality: "at most / just / only N <unit noun>", "alternatives"
        for m in re.finditer(r"\b(?:at most|just|only) " + NUMW + r"\b((?: [a-z-]+){0,3})", s, re.I):
            if m.group(1).lower() == "once":
                continue  # "each option at most once" is the per-option rule below
            words = m.group(2).lower().split()
            unit = next((UNIT_NOUNS[w.rstrip("s")] for w in words if w.rstrip("s") in UNIT_NOUNS), None)
            if unit is None and re.search(r"\b(misroute|return|failure|event)s?\b", m.group(2), re.I):
                continue  # "at most one misroute" belongs to a cohort statement
            if unit is None:
                prev_words = re.findall(r"[a-z]+", prev_text.lower())
                unit = next((UNIT_NOUNS[w.rstrip("s")] for w in prev_words if w.rstrip("s") in UNIT_NOUNS), "booking")
            n = to_number(m.group(1))
            out.append(_st("cardinality", s, [span(m, 1)] if m.group(1).isdigit() else [], unit_kind=unit, max=int(n)))
        if re.search(r"\balternatives\b", low):
            out.append(_st("cardinality", s, [], unit_kind="booking", max=1))
        if re.search(r"\beach option at most once\b", low):
            out.append(_st("cardinality", s, [], unit_kind="per_option", max=1))

        # --- caps over a named set of ads, and dated cap amounts
        if re.search(r"\bcap\b", low) and re.search(r"\bcovers?\b", low):
            ads = re.findall(r"\b(ad_\d+)\b", s)
            if len(ads) >= 2:
                out.append(_st("cap_members", s, [], subject="named cap", ads=ads))
        for m in re.finditer(r"\bcap\b[^.]*?effective on " + DATE + r" (?:was|is|of) " + MONEY, s, re.I):
            out.append(_st("dated_cap", s, [span(m, 2)], subject="named cap", effective_on=m.group(1), amount_usd=_money(m.group(2))))

        # --- per-ad value terms
        if re.search(r"\bcontribution\b", low) and re.search(r"\bad_\d+\b", s):
            eff = re.search(r"effective on " + DATE, s)
            for m in re.finditer(MONEY + r"(?: per [a-z ]+?)? for (ad_\d+)", s):
                out.append(_st("value_term", s, [span(m, 1)], ad_id=m.group(2), value_usd=_money(m.group(1)),
                               effective_on=eff.group(1) if eff else None,
                               after_incentive=bool(re.search(r"after (?:the )?(?:per-order )?incentive", low))))

        # --- test economics and timing
        for m in re.finditer(MONEY + r"(?: of media)? (?:per|for each|each) arm|" + MONEY + r"-per-arm", s, re.I):
            g = 1 if m.group(1) else 2
            out.append(_st("test_term", s, [span(m, g)], per_arm_usd=_money(m.group(g))))
        for m in re.finditer(r"one-time " + MONEY + r"(?: [a-z-]+)? fee|" + MONEY + r" (?:[a-z-]+ )?fee", s, re.I):
            g = 1 if m.group(1) else 2
            out.append(_st("test_term", s, [span(m, g)], one_time_fee_usd=_money(m.group(g))))
        if re.search(r"report|settle|readout|result|review|deadline", low):
            for m in re.finditer(r"\b(?:by|on|before) (?:the )?" + MONTH + r" (\d{1,2})\b", s):
                out.append(_st("test_term", s, [span(m, 2)], deadline=_month_day(m.group(1), m.group(2), as_of)))
            for m in re.finditer(r"\b(?:the )?" + MONTH + r" (\d{1,2}) (?:result deadline|readout)", s):
                out.append(_st("test_term", s, [span(m, 2)], deadline=_month_day(m.group(1), m.group(2), as_of)))

        # --- projection rounding
        if re.search(r"\bproject", low):
            if re.search(r"round(?:ing|ed)? down", low):
                out.append(_st("projection", s, [], rounding="floor"))
            elif re.search(r"round(?:ing|ed)? up", low):
                out.append(_st("projection", s, [], rounding="ceil"))

        # --- cohort counts that bound a pending rate
        for m in re.finditer(r"\b(\d+)-[a-z]+ cohort", s):
            out.append(_st("cohort", s, [span(m, 1)], cohort_size=int(m.group(1))))
        for m in re.finditer(NUMW + r" (?:have been|were|are|is) (adjudicated|reviewed|settled|confirmed)\b", s):
            out.append(_st("cohort", s, [span(m, 1)] if m.group(1).isdigit() else [], resolved=int(to_number(m.group(1)))))
        for m in re.finditer(NUMW + r" (?:are|remain|is) (unresolved|pending|open)\b", s):
            out.append(_st("cohort", s, [span(m, 1)] if m.group(1).isdigit() else [], unresolved=int(to_number(m.group(1)))))
        for m in re.finditer(r"\brecords (\d+) [a-z-]+ among the (\d+) (?:adjudicated|reviewed|settled)", s):
            out.append(_st("cohort", s, [span(m, 1), span(m, 2)], observed=int(m.group(1)), resolved=int(m.group(2))))
        for m in re.finditer(r"\beach unresolved [a-z-]+ can add at most " + NUMW + r"\b", s):
            out.append(_st("cohort", s, [span(m, 1)] if m.group(1).isdigit() else [], max_per_unresolved=int(to_number(m.group(1)))))
        for m in re.finditer(r"\bdenominator stays (\d+)", s):
            out.append(_st("cohort", s, [span(m, 1)], cohort_size=int(m.group(1))))

        # --- question-supplied booking options with projected counts
        label_m = re.match(r"\s*([A-Z][\w -]*?):\s", s)
        legs = []
        leg_rx = (r"(?:spend|and) " + MONEY + r" on (?:(" + "|".join(map(re.escape, regions)) + r") )?(ad_\d+)"
                  r"(?: in (" + "|".join(map(re.escape, regions)) + r"))? for (\d+)(?: [a-z ]*?(?:orders?|outcomes?|units?))?"
                  r"(?: from (\d+) [a-z]+)?(?: with (\d+) expected [a-z]+)?") if regions else None
        if leg_rx:
            for m in re.finditer(leg_rx, s):
                legs.append({"amount_usd": _money(m.group(1)), "region": m.group(2) or m.group(4), "ad_id": m.group(3),
                             "outcomes": int(m.group(5)), "sec_den": int(m.group(6)) if m.group(6) else None,
                             "sec_num": int(m.group(7)) if m.group(7) else None,
                             "spans": [span(m, i) for i in (1, 5, 6, 7) if m.group(i)]})
        if legs and label_m:
            opt = _st("option", s, [sp for leg in legs for sp in leg["spans"]], label=label_m.group(1).strip(),
                      legs=[{k: v for k, v in leg.items() if k != "spans"} for leg in legs])
            options.append(opt)
            out.append(opt)
        for m in re.finditer(r"\bThe ([a-z][\w -]*?) projects ", s):
            label = m.group(1)
            pairs = re.findall(r"(\d+) [a-z]+ from (\d+) (" + "|".join(map(re.escape, regions)) + r")", s) if regions else []
            pairs += [(a, b, c) for a, b, c in re.findall(r"and (\d+) from (\d+) (" + "|".join(map(re.escape, regions)) + r")", s)] if regions else []
            spans = [(s0 + x.start(i), s0 + x.end(i)) for x in re.finditer(r"(\d+) [a-z]+ from (\d+)|and (\d+) from (\d+)", s)
                     for i in range(1, 5) if x.group(i)]
            out.append(_st("option_counts", s, spans, label=label,
                           legs=[{"region": r, "sec_num": int(a), "sec_den": int(b)} for a, b, r in dict.fromkeys(pairs)]))
        for m in re.finditer(r"\bThe ([a-z][\w -]*?) overlaps (?:both|all|the other) ([a-z]+)", s):
            out.append(_st("option_overlap", s, [], label=m.group(1), with_kind=m.group(2)))
        if re.search(r"cannot be prorated|fixed booking options|no partial", low):
            out.append(_st("info", s, [], note="supplied options are all-or-nothing"))

        # --- normalisation bases and stress tests (information for the trace)
        for m in re.finditer(r"\bper \$?(100|1,000|1000)\b", s):
            out.append(_st("info", s, [span(m, 1)], note="rate basis"))
        for m in re.finditer(r"\b(?:one (?:more|additional)|a second|second) (returns?|failures?|substitutions?|no-shows?|misroutes?|"
                             r"cancellations?|uninstalls?|rejections?)\b", s, re.I):
            out.append(_st("stress", s, [], k=1, event_phrase=m.group(1)))
        prev_text = s
    return out


# ====================================================================== ad-limit notes
NOTE_CLASSES = {
    "superseded": r"provisional|preliminary|earlier|initial|unsigned|first quote|working draft|mock-up|supersed",
    "future": r"^next|next-cycle|not approved for the current|too late|later assignment|next week|next review|after the next|"
              r"resumes at|returns at the later|restores|replaces [^.]* in the next|begins \d{4}",
    "all_or_nothing": r"indivisible|no partial|full \$\d+(?:\.\d+)? booking|full block",
    "value_terms": r"contribution is \$|contribution \$",
    "zero_capacity": r"no remaining|names the other market|cannot be used",
    "capacity": r"\$\d+ of additional spend|stock supports|capacity|ceiling|clearance|approval|available",
    "test_terms": r"per arm|each arm|setup|readout|recipients|test slot|experiment",
    "creative_condition": r"\b(requires?|must|only|cannot|excluded|keep|show|visible|legible|needs?|use the|do not)\b",
    "crosscheck": r"cross-check",
}


def read_limit_note(limit: dict) -> dict:
    """Classes and typed facts in one ad-limit note."""
    text = limit["reason"]
    classes = [k for k, rx in NOTE_CLASSES.items() if re.search(rx, text, re.I)]
    facts: dict = {"classes": classes, "all_or_nothing": "all_or_nothing" in classes}
    m = re.search(r"Contribution is " + MONEY + r" per qualifying", text, re.I)
    if m:
        facts["value_usd"] = _money(m.group(1))
        facts["after_incentive"] = not re.search(r"before the per-order incentive|before incentive", text, re.I)
    per_arm = re.search(MONEY + r" (?:for each|per|each) arm|media floor is " + MONEY, text, re.I)
    if per_arm:
        facts["per_arm_usd"] = _money(per_arm.group(1) or per_arm.group(2))
    fee = re.search(r"setup is " + MONEY + r" once|one-time " + MONEY, text, re.I)
    if fee:
        facts["one_time_fee_usd"] = _money(fee.group(1) or fee.group(2))
    stated = [_money(x) for tup in re.findall(r"full " + MONEY + r" booking|" + MONEY + r" total", text) for x in tup if x]
    if stated and limit.get("max_spend_usd") is not None and any(abs(v - limit["max_spend_usd"]) > 0.005 for v in stated):
        facts["inconsistency"] = f"note states {stated} but max_spend_usd is {limit['max_spend_usd']}"
    plain_only = set(classes) <= {"capacity", "crosscheck"} and "creative_condition" not in classes
    facts["condition_note"] = None if plain_only or facts["all_or_nothing"] or "value_terms" in classes else text
    return facts


# ====================================================================== measurement definitions
def read_definition(text: str) -> list[str]:
    tags = []
    for tag, rx in {"replaces_earlier_snapshot": r"replacing|replaces", "review_open": r"still open|pending|under review",
                    "final": r"\bfinal\b|after reconciliation", "different_exercise": r"peer exercise|next step",
                    "window": r"window|through"}.items():
        if re.search(rx, text, re.I):
            tags.append(tag)
    return tags


# ====================================================================== asks
# What a question asks the plan to state. Each ask gets one or more types by
# cue words; code types are answered from computed facts (answers.py), model
# types are left for the judgement layer with those facts attached.
ASK_LEAD = re.compile(r"^(?:Then |Also |And |Please |Next, )?(State|Report|Show|Give|Estimate|Forecast|Include|List|Explain|Say|"
                      r"Tell|Name|Identify|Quantify|Calculate|Compute|Provide|Specify|Describe|Rank|Compare|Determine|"
                      r"Propose|Recommend|Confirm|Decide|Design|Write|Draft|Find|Suggest|Outline|Plan|Check|Judge|Assess|Review|Sketch)\b", re.I)
ASK_TYPES = [
    # (type, layer, cue regex)
    ("allocation", "code", r"\b(fund|spend|split|book|buy|allocat\w*|commit|reserve|bookable|go into|earns?|run next|lead|"
                           r"where (?:should|could|would|can)|how much|how many dollars|next \$|bookings?|rollout|money|finance|next budget|fill|"
                           r"the amount|extend|which (?:\w+ ){0,3}(?:version|ad|creative|product|placement|option))\b"),
    ("value", "code", r"\b(value|contribution|pay for itself|net)\b"),
    ("planned_counts", "code", r"\b(counts?|combined|projected|expected|forecast|share of|how many (?!dollars))"),
    ("cushion", "code", r"\b(cushion|headroom|points? of room|margin|tolerate|percentage-point|gap)\b"),
    ("bounds", "code", r"\b(best-|worst-case|worst case|best case|uncertain\w*)"),
    ("stress", "code", r"\b(if one|one more|one additional|one fewer|second (?:return|failure|substitution|cancellation|no-show)|"
                       r"reversed|would push|would mean)"),
    ("spare_room", "code", r"\b(expand|take more|could still|remaining|unused|left over|spare|new money|small amount)\b"),
    ("order", "code", r"\b(order in which|spending order|sequence|rank|which [\w\s-]{0,40} first(?=\?|,| then))"),
    ("blockers", "code", r"\b(block\w*|exclu\w*|cannot|can't|why|out of scope|ineligible|stops?)\b"),
    ("timing", "code", r"\b(today|now|wait|pending|deadline|review date|lands?|arriv\w*|cutoff|before the next|next week|tomorrow|"
                       r"would change)\b"),
    ("test_feasibility", "code", r"(budget|cost|review date|afford)\W+(?:\w+\W+){0,8}?(test(?!-)|comparison|arms?|support it)\b|"
                                 r"support it\b"),
    ("comparison_result", "code", r"\b(completed (?:arms|test|trial|comparison)|what did the (?:completed )?(?:comparison|trial|test)|"
                                  r"actually show|readout supports|existing comparison supports|historical result|observed lift|"
                                  r"what ran|what actually changed|result of the completed|trial establish|compare (?:the )?(?:[\w-]+ ){0,3}(?:results|arms|cuts))"),
    ("creative", "model", r"\b(image|visual|opening|shot|timestamp|wording|copy|caption|on-screen|visible|artwork|art|button|"
                          r"creative edit|edit|frame|scene|cue|lead the ad|appear before|show its audience|plainly|sizing guide|"
                          r"presentation|montage|message|cuts?|availability|callout|showing|instruction|shorter version|detail|borrow\w*|"
                          r"refresh|cards?|asset|sentence|line of copy|wording|headline)\b"),
    ("benchmark", "model", r"\b(benchmark|engagement target)\b"),
    ("definition", "model", r"\b(breakdown|claim|credit)\b"),
    ("test_design", "model", r"\b(propose|recommend|design|next test|follow-up|how would you test|should happen to the test|two-arm|"
                             r"revise the comparison|isolate|switching|a/b|different assignment|controlled|proposed [\w\s]{0,20}comparison|"
                             r"test (?:a|the|one|it))\b"),
]
CODE_ASK_TYPES = [t for t, layer, _ in ASK_TYPES if layer == "code"]


def read_asks(question: str) -> list[dict]:
    """Questions and imperative requests in the text, each with its ask types."""
    out = []
    for s0, s1, s in sentences_with_offsets(question):
        s = s.strip()
        if not (s.endswith("?") or ASK_LEAD.match(s)):
            continue
        types = [t for t, _layer, rx in ASK_TYPES if re.search(rx, s, re.I)]
        out.append({"kind": "ask", "source_text": s, "spans": [], "at": s0, "types": types,
                    "code_types": [t for t in types if t in CODE_ASK_TYPES],
                    "model_types": [t for t in types if t not in CODE_ASK_TYPES]})
    return out
