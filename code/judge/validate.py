"""Code checks on every item the model returns. An item that fails any check is
dropped and recorded with the reason; only accepted items reach the plan."""
from __future__ import annotations

import re

from planner.answers import MD_RX, numbers_of
from planner.render_util import num

TS_RX = re.compile(r"(\d{1,2}):(\d{2})(?:\.\d+)?\s*[–-]\s*(\d{1,2}):(\d{2})(?:\.\d+)?")
DIGITS_RX = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
ID_RX = re.compile(r"\b[\w-]+_\d+\b")
MONTHS = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}


def digits(text: str) -> set[float]:
    """Numbers written as digits, ignoring IDs, timestamps and month-day dates."""
    t = TS_RX.sub(" ", ID_RX.sub(" ", text or ""))
    t = MD_RX.sub(" ", t)
    t = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", t)
    return {float(x.replace(",", "")) for x in DIGITS_RX.findall(t)}


def _norm(s: str) -> str:
    s = (s or "").replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", s).strip().lower()


class Context:
    def __init__(self, ds, req, packet_text: str, index: dict, facts: list[dict], rationale: str, test_budget,
                 labels: dict, allocations: list[dict]):
        p = index["packet"]
        self.req = req
        self.allowed = set(numbers_of(packet_text)) | {float(x) for f in facts for x in f["numbers"]} | set(digits(packet_text))
        self.dates = {f"{m}-{d}" for m, d in re.findall(r"\b\d{4}-(\d{2})-(\d{2})\b", packet_text)}
        self.campaign_ads = {a for a, r in ds.ads.items() if r["campaign_id"] == req["campaign_id"] and r["ad_source"] == "campaign"}
        self.packet_ads = {a["ad_id"] for a in p["ads"]}
        self.segments = {s["segment_report_id"]: d["ad_id"] for d in p["video_segments"].values() for s in d["segments"]}
        self.video_end = {}
        for d in p["video_segments"].values():
            for s in d["segments"]:
                self.video_end[d["ad_id"]] = max(self.video_end.get(d["ad_id"], 0.0), float(s["to"][:-1]))
        self.comparisons = {c["comparison_id"] for c in p["comparisons"] if c["visible_at_cutoff"]}
        self.conditions = {(pl["ad_limit"]["limit_id"], pl["ad_id"]): pl for pl in p["placements"]
                           if pl.get("ad_limit") and pl["ad_limit"]["has_creative_condition"]}
        self.references = {r["delivery_id"] for r in p["reference_deliveries"] if r.get("found")}
        self.model_asks = {a["ask_number"]: a for a in p["asks"] if a["needs_judgement"]}
        self.ad_copy = {a["ad_id"]: a["copy"] or "" for a in p["ads"]}
        self.wanted = set(p["judgement_wanted"])
        self.facts = facts
        self.scope_labels = labels
        self.allocations = allocations
        self.single_edit = bool(re.search(r"\b(single|one)\b[^.?!]{0,30}\b(edit|change|element|variable|test)", req["question"], re.I))
        self.funded_ads = {a["ad_id"] for a in p["code_decision"]["allocations"]}
        self.rationale = rationale
        self.limit_value = float(req["secondary_limit_pct"])
        self.test_budget = test_budget

    def prose_ok(self, text: str) -> list[str]:
        from .guard import output_problems
        bad = output_problems(text) + [f"number {x:g} is not in the packet" for x in sorted(digits(text)) if not any(abs(x - a) < 0.006 for a in self.allowed)]
        for m, d in re.findall(r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\w* (\d{1,2})\b", text or ""):
            if f"{MONTHS[m.lower()]:02d}-{int(d):02d}" not in self.dates:
                bad.append(f"date {m} {d} is not in the packet")
        return bad


def _source_ok(ctx: Context, sid: str | None, ad: str | None) -> list[str]:
    if sid is None:
        return []
    if sid in ctx.segments:
        return [] if ad is None or ctx.segments[sid] == ad else [f"{sid} is not a segment of {ad}"]
    if sid in ctx.comparisons or sid in ctx.packet_ads:
        return []
    return [f"source {sid} is not evidence in this case"]


def mmss(sec: float) -> str:
    m, r = divmod(round(sec, 2), 60)
    whole = int(r)
    frac = f"{r - whole:.2f}"[1:].rstrip("0").rstrip(".")
    return f"{int(m):02d}:{whole:02d}{frac}"


def check_recommendation(ctx: Context, r: dict) -> list[str]:
    bad = [] if ctx.wanted & {"creative", "test_design"} else ["the question asks for no creative judgement"]
    ad = r["ad_variant_id"]
    if ad is not None and ad not in ctx.campaign_ads:
        bad.append(f"{ad} is not a client ad of this campaign")
    if not r["element"].strip() or not r["proposed_change"].strip():
        bad.append("element and proposed change are required")
    bad += _source_ok(ctx, r["source_id"], ad)
    kind = r["reference_kind"]
    if kind == "video_window":
        a, b = r["window_start_s"], r["window_end_s"]
        end = ctx.video_end.get(ad)
        if end is None:
            bad.append("a video window needs a client ad with reported video segments")
        elif a is None or b is None or not (0 <= a < b <= end + 0.05):
            bad.append(f"video window {a}-{b}s is not inside the reported video (0-{end:g}s)")
    elif kind == "copy_line":
        quote = _norm(r["reference_text"] or "").strip(" .\"'")
        if not quote or not any(quote in _norm(ctx.ad_copy.get(x, "")) for x in (ad, r["source_id"]) if x):
            bad.append("the quoted copy line is not in the copy of the named ad or source ad")
    elif kind == "image_detail" and not (r["reference_text"] or "").strip():
        bad.append("an image detail reference needs text")
    for field in ("proposed_change", "reason") + (("reference_text",) if kind == "image_detail" else ()):
        bad += ctx.prose_ok(r[field] or "")
    return bad


def reference_of(r: dict) -> str | None:
    """The reference written to the output: code formats video windows itself."""
    if r["reference_kind"] == "video_window":
        return f"{mmss(r['window_start_s'])}–{mmss(r['window_end_s'])}"
    if r["reference_kind"] in ("image_detail", "copy_line"):
        return r["reference_text"].strip()
    return None


def check_test(ctx: Context, t: dict) -> list[str]:
    bad = [] if "test_design" in ctx.wanted else ["the question asks for no test design"]
    if len(t["arms"]) != 2 or not all(a.strip() for a in t["arms"]):
        bad.append("a test needs exactly two named arms")
    if not t["varied"]:
        bad.append("a test must vary something")
    if ctx.single_edit and len(t["varied"]) != 1:
        bad.append("the question asks for a single edit, so exactly one element may vary")
    if not t["held_fixed"]:
        bad.append("a test must say what is held fixed")
    pcts = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*%", t["decision_rule"])]
    if not any(abs(x - ctx.limit_value) < 1e-6 for x in pcts):
        bad.append(f"the decision rule must name the {num(ctx.limit_value)}% secondary limit")
    if t["base_ad_id"] is not None and t["base_ad_id"] not in ctx.campaign_ads:
        bad.append(f"{t['base_ad_id']} is not a client ad of this campaign")
    for x in t["arms"] + t["varied"] + t["held_fixed"] + [t["decision_rule"]]:
        bad += ctx.prose_ok(x)
    return bad


def check_verdict(ctx: Context, v: dict) -> list[str]:
    pl = ctx.conditions.get((v["limit_id"], v["ad_id"]))
    if pl is None:
        return [f"{v['limit_id']} does not set a creative condition for {v['ad_id']} here"]
    if not v["quoted_condition"].strip() or _norm(v["quoted_condition"]) not in _norm(pl["ad_limit"]["note"]):
        return ["the quoted condition is not copied from the limit note"]
    return []


def check_reference(ctx: Context, r: dict) -> list[str]:
    bad = [] if r["delivery_id"] in ctx.references else [f"{r['delivery_id']} is not a reference delivery of this case"]
    return bad + ctx.prose_ok(r["why"])


def check_answer(ctx: Context, a: dict) -> list[str]:
    bad = [] if a["ask_number"] in ctx.model_asks else [f"ask {a['ask_number']} does not need judgement"]
    return bad + ctx.prose_ok(a["answer"])


def check_addition(ctx: Context, text: str) -> list[str]:
    from planner.audit import audit_rationale
    au = audit_rationale(text, ctx.facts, ctx.req, ctx.scope_labels, ctx.allocations)
    bad = [f"number {x:g} is not in the plan's facts" for x in au["untraceable_numbers"]]
    bad += [f"date {d} is not in the plan's facts" for d in au["untraceable_dates"]]
    if len(text.split()) > 30:
        bad.append(f"addition has {len(text.split())} words (max 30)")
    if len((ctx.rationale + " " + text).split()) > 95:
        bad.append("the rationale would exceed 95 words")
    return bad


def validate(output: dict, ctx: Context) -> tuple[dict, list[dict]]:
    accepted = {k: [] for k in ("creative_recommendations", "proposed_tests", "creative_condition_verdicts", "reference_verdicts", "ask_answers")}
    accepted["rationale_addition"] = None
    rejected = []
    checks = {"creative_recommendations": check_recommendation, "proposed_tests": check_test,
              "creative_condition_verdicts": check_verdict, "reference_verdicts": check_reference, "ask_answers": check_answer}
    for key, fn in checks.items():
        for item in output.get(key) or []:
            why = fn(ctx, item)
            if why:
                rejected.append({"kind": key, "item": item, "why": why})
            else:
                accepted[key].append(item)
    if output.get("rationale_addition"):
        text = output["rationale_addition"].strip()
        why = check_addition(ctx, text)
        if why:
            rejected.append({"kind": "rationale_addition", "item": text, "why": why})
        else:
            accepted["rationale_addition"] = text if text.endswith((".", "!", "?")) else text + "."
    return accepted, rejected
