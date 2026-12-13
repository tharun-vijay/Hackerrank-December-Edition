"""Checklist evaluator for the planner (code layer plus judgement layer).

    python3 code/evaluation/main.py gold     # compare planner vs the 37 worked plans
    python3 code/evaluation/main.py scored   # contract + invariant checks on output.csv
    python3 code/evaluation/main.py          # both

The gold check re-runs the planner in-process on the sample requests and
compares allocations, unallocated budget and decision metrics field by field.
The scored check reads the generated CSV and re-derives every constraint from
the dataset with its own small helpers (it does not reuse the policy code), so
a bug in the planner cannot hide itself.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE_DIR))

from planner.data import DEFAULT_DATASET, REPO_ROOT, Dataset, read_requests  # noqa: E402
from planner.pipeline import plan_request  # noqa: E402
from planner.render import COLUMNS  # noqa: E402

EVAL_DIR = Path(__file__).resolve().parent
TOL_MONEY = 0.005
TOL_METRIC = 0.011
JSON_COLS = [c for c in COLUMNS if c.endswith("_json")]


def _close(a, b, tol):
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) <= tol


# ====================================================================== gold
def compare_case(mine: dict, gold: dict) -> dict:
    res = {"alloc": True, "unalloc": True, "metrics": True, "diffs": [], "info": []}

    ga = sorted((a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"])) for a in json.loads(gold["allocations_json"]))
    ma = sorted((a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"])) for a in json.loads(mine["allocations_json"]))
    if len(ga) != len(ma) or any(g[:2] != m[:2] or not _close(g[2], m[2], TOL_MONEY) for g, m in zip(ga, ma)):
        res["alloc"] = False
        res["diffs"].append(f"allocations: expected {ga} got {ma}")

    if not _close(gold["unallocated_budget_usd"], mine["unallocated_budget_usd"], TOL_MONEY):
        res["unalloc"] = False
        res["diffs"].append(f"unallocated_budget_usd: expected {gold['unallocated_budget_usd']} got {mine['unallocated_budget_usd']}")

    gm = {(m["ad_variant_id"], (m.get("scope") or {}).get("scope_id")): m for m in json.loads(gold["decision_metrics_json"])}
    mm = {(m["ad_variant_id"], (m.get("scope") or {}).get("scope_id")): m for m in json.loads(mine["decision_metrics_json"])}
    missing, extra = sorted(set(gm) - set(mm)), sorted(set(mm) - set(gm))
    if missing or extra:
        res["metrics"] = False
        res["diffs"].append(f"decision_metrics rows: missing {missing} extra {extra}")
    for key in sorted(set(gm) & set(mm)):
        g, m = gm[key], mm[key]
        for part, fields in (("primary", ("name", "unit", "status", "value")),
                             ("secondary", ("name", "status", "value", "operator", "limit", "meets_limit"))):
            for f in fields:
                gv, mv = g[part].get(f), m[part].get(f)
                same = _close(gv, mv, TOL_METRIC) if f in ("value", "limit") and not isinstance(gv, bool) else gv == mv
                if not same:
                    res["metrics"] = False
                    res["diffs"].append(f"decision_metrics {key[0]}@{key[1]} {part}.{f}: expected {gv!r} got {mv!r}")
        for f in ("spend_usd", "qualifying_outcomes"):
            if f in g and not _close(g[f], m.get(f), TOL_METRIC):
                res["metrics"] = False
                res["diffs"].append(f"decision_metrics {key[0]}@{key[1]} {f}: expected {g[f]!r} got {m.get(f)!r}")

    # Extras (reported, not part of the pass/fail): citations and analyzed tests.
    gref = {r["source_id"] for r in json.loads(gold["evidence_refs_json"])}
    mref = {r["source_id"] for r in json.loads(mine["evidence_refs_json"])}
    res["ref_recall"] = (len(gref & mref), len(gref))
    res["ref_missing"] = sorted(gref - mref)
    gc = sorted(c["comparison_id"] for c in json.loads(gold["comparisons_json"]) if c.get("status") == "analyzed")
    mc = sorted(c["comparison_id"] for c in json.loads(mine["comparisons_json"]) if c.get("status") == "analyzed")
    res["analyzed_match"] = gc == mc
    if gc != mc:
        res["info"].append(f"analyzed comparisons: expected {gc} got {mc}")
    res["gold_has_proposed"] = any(c.get("status") == "proposed" for c in json.loads(gold["comparisons_json"]))
    res["gold_has_creative"] = gold["creative_recommendations_json"] != "[]"
    return res



# ---------------------------------------------------------------- rationale facts
_MON = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}
_WORDNUM = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
            "ten": 10, "second": 2, "single": 1, "no": 0}


def rationale_facts(text: str) -> set[str]:
    """Numbers, number words and month-day dates stated in a rationale (IDs removed)."""
    t = re.sub(r"\b[\w-]+_\d+\b", " ", text, flags=re.I)
    out = set()
    for m, d in re.findall(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w* (\d{1,2})\b", t, re.I):
        out.add(f"date:{_MON[m.lower()]:02d}-{int(d):02d}")
    for _y, m, d in re.findall(r"\b(\d{4})-(\d{2})-(\d{2})\b", t):
        out.add(f"date:{m}-{d}")
    t = re.sub(r"\b\d{4}-\d{2}-\d{2}\b", " ", t)
    t = re.sub(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w* \d{1,2}\b", " ", t, flags=re.I)
    t = re.sub(r"\b\d+-(?=[a-z])", " ", t, flags=re.I)  # "one-cup", "2-pack" style compounds
    for x in re.findall(r"\d+(?:,\d{3})*(?:\.\d+)?", t):
        out.add(f"n:{float(x.replace(',', '')):g}")
    for w, v in _WORDNUM.items():
        if w in ("no", "single"):
            continue
        if re.search(rf"\b{w}\b(?!-)", t, re.I):
            out.add(f"n:{v:g}")
    return out



# ---------------------------------------------------------------- judgement vs gold
_STOP = {"the", "a", "an", "and", "of", "in", "to", "for", "on", "with", "its", "at", "or"}


def _words(text: str) -> set[str]:
    return {w.rstrip("s") for w in re.findall(r"[a-z]+", (text or "").lower()) if w not in _STOP and len(w) > 2}


def _spans(text: str) -> set[int]:
    out = set()
    for a, b, c, d in re.findall(r"(\d{1,2}):(\d{2})\s*[–-]\s*(\d{1,2}):(\d{2})", text or ""):
        out |= set(range(int(a) * 60 + int(b), int(c) * 60 + int(d) + 1))
    return out


def compare_judgement(mine: dict, gold: dict) -> dict:
    """Creative recommendations and proposed tests against the worked plan."""
    g_recs, m_recs = json.loads(gold["creative_recommendations_json"]), json.loads(mine["creative_recommendations_json"])
    g_tests = [c for c in json.loads(gold["comparisons_json"]) if c.get("status") == "proposed"]
    m_tests = [c for c in json.loads(mine["comparisons_json"]) if c.get("status") == "proposed"]
    rec_hits = ref_hits = 0
    for g in g_recs:
        cands = [m for m in m_recs if m.get("ad_variant_id") == g.get("ad_variant_id")
                 and _words(m.get("element")) & _words(g.get("element"))]
        rec_hits += bool(cands)
        ref_hits += any(_spans(m.get("reference")) & _spans(g.get("reference")) for m in cands) if _spans(g.get("reference")) else 0
    test_hits = 0
    for g in g_tests:
        test_hits += any(_words(" ".join(m["varied"])) & _words(" ".join(g["varied"])) for m in m_tests)
    return {"gold_recs": len(g_recs), "rec_hits": rec_hits, "gold_ts": sum(1 for g in g_recs if _spans(g.get("reference"))),
            "ts_hits": ref_hits, "my_recs": len(m_recs), "gold_tests": len(g_tests), "test_hits": test_hits, "my_tests": len(m_tests)}


def run_gold(ds: Dataset, out_md: Path) -> int:
    reqs = read_requests(ds.dir / "sample_marketing_requests.csv")
    with open(ds.dir / "sample_output.csv", encoding="utf-8", newline="") as fh:
        gold = {r["case_id"]: r for r in csv.DictReader(fh)}
    results = {}
    for req in reqs:
        row, _ = plan_request(ds, req)
        results[req["case_id"]] = compare_case(row, gold[req["case_id"]])
        gf, mf = rationale_facts(gold[req["case_id"]]["rationale"]), rationale_facts(row["rationale"])
        results[req["case_id"]]["rat"] = (len(gf & mf), len(gf), sorted(gf - mf), len(row["rationale"].split()))
        results[req["case_id"]]["judge"] = compare_judgement(row, gold[req["case_id"]]) | {"status": _["judgement"]["status"]}

    n = len(results)
    tot = {k: sum(r[k] for r in results.values()) for k in ("alloc", "unalloc", "metrics", "analyzed_match")}
    rec_hit = sum(r["ref_recall"][0] for r in results.values())
    rec_all = sum(r["ref_recall"][1] for r in results.values())
    missing_types = Counter(re.sub(r"_\d+$", "", s) for r in results.values() for s in r["ref_missing"])
    rat_hit = sum(r["rat"][0] for r in results.values())
    rat_all = sum(r["rat"][1] for r in results.values())
    rat_words = sorted(r["rat"][3] for r in results.values())
    jt = {k: sum(r["judge"][k] for r in results.values()) for k in
          ("gold_recs", "rec_hits", "gold_ts", "ts_hits", "my_recs", "gold_tests", "test_hits", "my_tests")}
    jstatus = Counter(r["judge"]["status"] for r in results.values())

    lines = ["# Sample checklist: code-only planner vs the 37 worked plans", "",
             "Generated by `python3 code/evaluation/main.py gold`. Pass/fail covers allocations, unallocated budget "
             "and decision metrics; citations and analyzed comparisons are reported for information.", "",
             "| Check | Passing |", "| --- | --- |",
             f"| Allocations (ad, scope, amount) | {tot['alloc']}/{n} |",
             f"| Unallocated budget | {tot['unalloc']}/{n} |",
             f"| Decision metrics (rows, values, statuses, limit checks) | {tot['metrics']}/{n} |",
             f"| Analyzed comparison IDs (info) | {tot['analyzed_match']}/{n} |",
             f"| Evidence-ref recall (info) | {rec_hit}/{rec_all} gold source IDs cited |",
             f"| Rationale fact recall (info) | {rat_hit}/{rat_all} numbers and dates of the gold rationales stated |", "",
             f"Rationale length: median {rat_words[len(rat_words) // 2]} words, longest {rat_words[-1]}.", "",
             "## Judgement layer (info)", "",
             f"- Status by case: " + ", ".join(f"{k} {v}" for k, v in sorted(jstatus.items())) + ".",
             f"- Creative recommendations: {jt['rec_hits']}/{jt['gold_recs']} gold recommendations matched on ad and element; "
             f"{jt['ts_hits']}/{jt['gold_ts']} gold timestamps overlapped; {jt['my_recs']} recommendations written in total.",
             f"- Proposed tests: {jt['test_hits']}/{jt['gold_tests']} gold tests matched on the varied element; {jt['my_tests']} written in total.", "",
             "Gold source types we do not cite yet: " + (", ".join(f"{k} {v}" for k, v in missing_types.most_common()) or "none") + ".", "",
             "Left for the model layer: creative recommendations ("
             f"{sum(r['gold_has_creative'] for r in results.values())} gold cases) and proposed tests "
             f"({sum(r['gold_has_proposed'] for r in results.values())} gold cases).", "",
             "| case_id | allocations | unallocated | metrics | ref recall | rationale facts | facts missed |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for cid, r in results.items():
        mark = lambda ok: "PASS" if ok else "FAIL"  # noqa: E731
        lines.append(f"| {cid} | {mark(r['alloc'])} | {mark(r['unalloc'])} | {mark(r['metrics'])} | {r['ref_recall'][0]}/{r['ref_recall'][1]} "
                     f"| {r['rat'][0]}/{r['rat'][1]} | {', '.join(r['rat'][2]) or '-'} |")
    fails = {c: r for c, r in results.items() if r["diffs"]}
    lines += ["", "## Differences", ""]
    if not fails:
        lines.append("None on the three checked fields.")
    for cid, r in fails.items():
        lines.append(f"### {cid}")
        lines += [f"- {d}" for d in r["diffs"]]
        lines.append("")
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(f"gold: allocations {tot['alloc']}/{n}, unallocated {tot['unalloc']}/{n}, metrics {tot['metrics']}/{n}; "
          f"analyzed comparisons {tot['analyzed_match']}/{n}; ref recall {rec_hit}/{rec_all}; "
          f"rationale fact recall {rat_hit}/{rat_all} (median {rat_words[len(rat_words) // 2]} words, max {rat_words[-1]}); "
          f"judgement: recs {jt['rec_hits']}/{jt['gold_recs']} (timestamps {jt['ts_hits']}/{jt['gold_ts']}, {jt['my_recs']} written), "
          f"tests {jt['test_hits']}/{jt['gold_tests']} ({jt['my_tests']} written); status " + ", ".join(f"{k} {v}" for k, v in sorted(jstatus.items())))
    for cid, r in fails.items():
        for d in r["diffs"]:
            print(f"  {cid}: {d}")
    print(f"report: {out_md}")
    return 0 if not fails else 1


# ==================================================================== scored
def _latest(rows, as_of):
    vis = [r for r in rows if r["reported_on"] <= as_of]
    return max(vis, key=lambda r: r["reported_on"]) if vis else None


def check_contract(path: Path, reqs: list[dict]) -> tuple[list[str], dict]:
    problems = []
    raw = path.read_bytes()
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError as e:
        problems.append(f"not UTF-8: {e}")
    if b"\r" in raw:
        problems.append("contains CR characters (expected LF line endings)")
    with open(path, encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader)
        records = list(reader)
    if header != COLUMNS:
        problems.append(f"header mismatch: {header}")
    rows = {}
    for rec in records:
        if len(rec) != len(COLUMNS):
            problems.append(f"record with {len(rec)} fields: {rec[:1]}")
            continue
        row = dict(zip(COLUMNS, rec))
        if row["case_id"] in rows:
            problems.append(f"duplicate case_id {row['case_id']}")
        rows[row["case_id"]] = row
    want = {r["case_id"] for r in reqs}
    if set(rows) != want:
        problems.append(f"case_id coverage: missing {sorted(want - set(rows))[:10]} extra {sorted(set(rows) - want)[:10]}")
    for cid, row in rows.items():
        for col in JSON_COLS:
            cell = row[col]
            try:
                val = json.loads(cell)
            except json.JSONDecodeError as e:
                problems.append(f"{cid} {col}: invalid JSON ({e})")
                continue
            if not isinstance(val, list) or not all(isinstance(x, dict) for x in val):
                problems.append(f"{cid} {col}: not an array of objects")
            if "\n" in cell or cell != json.dumps(val, ensure_ascii=False, separators=(",", ":")):
                problems.append(f"{cid} {col}: not compact single-line JSON")
        try:
            float(row["unallocated_budget_usd"])
        except ValueError:
            problems.append(f"{cid} unallocated_budget_usd not numeric")
        if not row["rationale"].strip():
            problems.append(f"{cid} empty rationale")
    return problems, rows


# ---------------------------------------------------------------- independent helpers
NUM_TEXT = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "once": 1}


def _text_numbers(text: str) -> set[float]:
    vals = {float(x.replace(",", "")) for x in NUM_TEXT.findall(text or "")}
    vals |= {float(v) for w, v in WORDS.items() if re.search(rf"\b{w}\b", text or "", re.I)}
    return vals


def _member(members: dict, ad: str, scope: str) -> bool:
    ads, scopes = members.get("ads"), members.get("scopes")
    return (ads is None or ad in ads) and (scopes is None or scope in scopes)


def _ok(value: float, op: str, thr: float) -> bool:
    return value <= thr + 1e-9 if op == "<=" else (value >= thr - 1e-9 if op == ">=" else abs(value - thr) <= 1e-9)


def recheck_constraint(c: dict, ds: Dataset, req: dict) -> list[str]:
    """The evaluator's own validation of a declared constraint (not planner code)."""
    bad = []
    if c.get("numbers") and c.get("source_text"):
        stated = _text_numbers(c["source_text"])
        bad += [f"{c['type']}: {v} not in its source text" for v in c["numbers"] if v is not None and float(v) not in stated]
    camp = {a for a, r in ds.ads.items() if r["campaign_id"] == req["campaign_id"]}
    scopes = {s["scope_id"] for s in ds.scopes_by_case.get(req["case_id"], [])}
    mem = c.get("members") or {}
    bad += [f"{c['type']}: {a} not a campaign ad" for a in mem.get("ads") or [] if a not in camp]
    bad += [f"{c['type']}: {s} not a case scope" for s in mem.get("scopes") or [] if s not in scopes]
    for leg in c.get("legs") or []:
        if leg["ad_id"] not in camp or leg["scope_id"] not in scopes:
            bad.append(f"option leg {leg['ad_id']}@{leg['scope_id']} outside the case")
    return bad


def validator_selftest(ds: Dataset) -> list[str]:
    """Seed constraints that must be rejected by both the planner validator and this evaluator."""
    from planner import constraints as C
    req = read_requests(ds.dir / "sample_marketing_requests.csv")[0]
    vocab = C.case_vocabulary(ds, req)
    from planner.pipeline import validation_context
    ctx = validation_context(ds, req, vocab)
    foreign_ad = next(a for a, r in ds.ads.items() if r["campaign_id"] != req["campaign_id"])
    seeds = [
        {"type": "cap", "source_id": req["case_id"], "source_text": "The shared cap is $120.", "numbers": [125.0],
         "members": {"ads": None, "scopes": None}, "amount_usd": 125.0, "kind": "named_cap"},
        {"type": "cap", "source_id": req["case_id"], "source_text": f"The cap covers {foreign_ad} at $50.", "numbers": [50.0],
         "members": {"ads": [foreign_ad], "scopes": None}, "amount_usd": 50.0, "kind": "named_cap"},
        {"type": "metric_gate", "source_id": req["case_id"], "source_text": "Require zero refunds.", "numbers": [],
         "metric": "made_up_refund_rate", "op": "==", "threshold": 0, "unit": "count", "scope": "leg", "mode": "settled", "role": "question"},
    ]
    out = []
    for s in seeds:
        if not C.validate(s, ctx):
            out.append(f"planner validator accepted a bad constraint: {s['source_text']}")
        if s["type"] != "metric_gate" and not recheck_constraint(s, ds, req):
            out.append(f"evaluator recheck accepted a bad constraint: {s['source_text']}")
    return out


def _pair_raw(ds, req, sid, ad, metric=None):
    """Settled outcomes and a metric's counts for an (ad, scope) from raw rows."""
    as_of = req["as_of"]
    metric = metric or req["secondary_metric"]
    dels = [d for d in ds.deliveries_by_scope.get(sid, []) if d["ad_id"] == ad]
    out = {"deliveries": dels, "outcomes": 0, "spend": sum(d["spend_usd"] for d in dels), "num": 0, "den": 0,
           "pending_out": False, "pending_sec": False, "pending_den": None}
    for d in dels:
        o = _latest([r for r in ds.outcomes_by_delivery[d["delivery_id"]] if r["event"] == req["success_event"]], as_of)
        s2 = _latest([r for r in ds.secondary_by_delivery[d["delivery_id"]] if r["metric"] == metric], as_of)
        if o is None or o["count"] is None:
            out["pending_out"] = True
        else:
            out["outcomes"] += o["count"]
        if s2 is None or s2["numerator"] is None or not s2["denominator"]:
            out["pending_sec"] = True
            out["pending_den"] = s2["denominator"] if s2 is not None and len(dels) == 1 else None
        else:
            out["num"] += s2["numerator"]
            out["den"] += s2["denominator"]
    return out


def check_case(ds: Dataset, req: dict, row: dict, trace: dict | None) -> list[str]:
    """Hard constraints: raw-data checks plus one checker per declared constraint type."""
    bad = []
    as_of, cid = req["as_of"], req["case_id"]
    allocs = [(a["ad_variant_id"], a["scope"]["scope_id"], float(a["allocation_usd"])) for a in json.loads(row["allocations_json"])]
    unalloc = float(row["unallocated_budget_usd"])
    total = sum(a for _, _, a in allocs)
    if abs(total + unalloc - req["budget_usd"]) > 0.01:
        bad.append(f"budget does not reconcile: allocations {total:g} + unallocated {unalloc:g} != {req['budget_usd']:g}")
    if unalloc < -0.005:
        bad.append("negative unallocated budget")
    cons = (trace or {}).get("constraints", [])
    for c in cons:
        bad += recheck_constraint(c, ds, req)
    by_type = defaultdict(list)
    for c in cons:
        by_type[c["type"]].append(c)
    case_scopes = {s["scope_id"]: s for s in ds.scopes_by_case.get(cid, [])}
    options = by_type["option"]
    funded_legs = []
    if options:  # supplied options: allocations must be exactly the legs of a valid option set
        remaining = Counter((a, s, round(x, 2)) for a, s, x in allocs)
        chosen = []
        for o in sorted(options, key=lambda o: -len(o["legs"])):
            need = Counter((l["ad_id"], l["scope_id"], round(l["amount_usd"], 2)) for l in o["legs"])
            if all(remaining[k] >= v for k, v in need.items()):
                remaining -= need
                chosen.append(o)
        if +remaining:
            bad.append(f"allocations {sorted(remaining)} are not legs of any supplied option")
        for o in chosen:
            for x in o["excludes"]:
                if any(c["label"] == x for c in chosen):
                    bad.append(f"supplied options {o['label']!r} and {x!r} exclude each other")
            funded_legs += o["legs"]
    req_gate = next((c for c in by_type["metric_gate"] if c.get("role") == "request"), None)
    per_scope = defaultdict(float)
    for ad, sid, amt in allocs:
        if amt <= 0:
            bad.append(f"non-positive allocation {ad}@{sid}")
        s = case_scopes.get(sid)
        if s is None:
            bad.append(f"{sid} is not a scope of {cid}")
            continue
        if s["eligible"] != 1:
            bad.append(f"{sid} is not eligible")
        per_scope[sid] += amt
        raw = _pair_raw(ds, req, sid, ad)
        if not raw["deliveries"]:
            bad.append(f"{ad} has no delivery history in {sid}")
            continue
        if ds.ads[ad]["ad_source"] != "campaign":
            bad.append(f"{ad} is a peer ad")
        lims = [l for l in ds.limits_by_scope.get(sid, []) if l["ad_id"] == ad and l["reported_on"] <= as_of and l["effective_on"] <= as_of]
        if lims:
            lim = max(lims, key=lambda l: (l["effective_on"], l["reported_on"]))
            if amt > lim["max_spend_usd"] + TOL_MONEY:
                bad.append(f"{ad}@{sid} {amt:g} exceeds ad limit {lim['limit_id']} {lim['max_spend_usd']:g}")
            if re.search(r"indivisible|No partial placement|full \$\d+(?:\.\d+)? booking", lim["reason"]) and abs(amt - lim["max_spend_usd"]) > TOL_MONEY:
                bad.append(f"{ad}@{sid} {amt:g} is a partial all-or-nothing booking ({lim['max_spend_usd']:g})")
        if options:
            continue  # supplied legs are judged on their projected counts below
        if raw["pending_out"] or raw["outcomes"] <= 0:
            bad.append(f"{ad}@{sid} funded without settled qualifying outcomes")
        sup = next((c for c in by_type["supplement"] if raw["pending_sec"] and raw["pending_den"] == c.get("cohort_size")), None)
        if raw["pending_sec"] and sup is None:
            bad.append(f"{ad}@{sid} funded without a settled secondary report")
        elif req_gate:
            if sup:
                worst_n = sup["observed"] + sup.get("max_per_unresolved", 1) * sup["unresolved"] if req_gate["op"] == "<=" else sup["observed"]
                rate = 100.0 * worst_n / sup["cohort_size"]
            else:
                rate = 100.0 * raw["num"] / raw["den"]
            if not _ok(rate, req_gate["op"], req_gate["threshold"]):
                bad.append(f"{ad}@{sid} secondary {rate:.2f}% fails {req_gate['op']} {req_gate['threshold']:g}" + (" (worst case)" if sup else ""))
        for t in by_type["evidence_threshold"]:
            if raw["outcomes"] < t["n"]:
                bad.append(f"{ad}@{sid} has {raw['outcomes']} outcomes, below the required {t['n']}")
        for g in by_type["metric_gate"]:
            if g.get("role") != "question" or g["scope"] != "leg":
                continue
            graw = _pair_raw(ds, req, sid, ad, g["metric"])
            if graw["pending_sec"]:
                bad.append(f"{ad}@{sid} funded without a settled {g['metric']}")
                continue
            val = graw["num"] if g["unit"] == "count" else 100.0 * graw["num"] / graw["den"]
            if not _ok(val, g["op"], g["threshold"]):
                bad.append(f"{ad}@{sid} {g['metric']} {val:g} fails {g['op']} {g['threshold']:g}")
        if req["objective"] == "net_value":
            terms = [c for c in by_type["value_term"] if _member(c["members"], ad, sid)]
            if terms:
                t = max(terms, key=lambda c: ((c["members"].get("ads") is not None) + (c["members"].get("scopes") is not None), c.get("effective_on") or ""))
                v = t["value_usd"] - (req["incentive_cost_usd"] or 0 if t["deduct_incentive"] else 0)
                outcomes = amt * raw["outcomes"] / raw["spend"]
                if any(p["rounding"] == "floor" for p in by_type["projection"]):
                    outcomes = int(outcomes + 1e-9)
                if outcomes * v - amt <= 0:
                    bad.append(f"{ad}@{sid} expected net value {outcomes * v - amt:.2f} is not positive")
            else:
                bad.append(f"{ad}@{sid} funded without a contribution value")
    for sid, amt in per_scope.items():
        cap = case_scopes[sid]["max_spend_usd"]
        if cap is not None and amt > cap + TOL_MONEY:
            bad.append(f"{sid} total {amt:g} exceeds scope cap {cap:g}")
    # declared constraint types
    for c in by_type["cap"]:
        used = sum(x for a, s, x in allocs if _member(c["members"], a, s))
        if used > c["amount_usd"] + TOL_MONEY:
            bad.append(f"cap {c['kind']} {c['source_id']} {c['amount_usd']:g} exceeded ({used:g})")
    for c in by_type["creative_gate"]:
        for a, s_, x in allocs:
            if _member(c["members"], a, s_):
                bad.append(f"{a}@{s_} is funded although its creative fails the condition in {c['source_id']}")
        if c.get("quoted_condition") and re.sub(r"\s+", " ", c["quoted_condition"]).strip().lower() not in re.sub(r"\s+", " ", c["source_text"]).lower():
            bad.append(f"creative gate {c['source_id']} quotes text that is not in its note")
    for c in by_type["booking_unit"]:
        for a, s, x in allocs:
            if _member(c["members"], a, s) and abs(x - c["price_usd"]) > TOL_MONEY:
                bad.append(f"{a}@{s} {x:g} is not the full all-or-nothing amount {c['price_usd']:g}")
    for c in by_type["cardinality"]:
        n = len(allocs) if c["unit_kind"] == "booking" else (
            sum(1 for a, s, _ in allocs if any(_member(u["members"], a, s) for u in by_type["booking_unit"])) if c["unit_kind"] == "all_or_nothing" else 0)
        if options and c["unit_kind"] == "booking":
            n = len({o["label"] for o in options if all((l["ad_id"], l["scope_id"]) in {(a, s) for a, s, _ in allocs} for l in o["legs"])})
        if n > c["max"]:
            bad.append(f"{n} {c['unit_kind']} bookings exceed the limit of {c['max']}")
    if options and funded_legs:
        for g in by_type["metric_gate"]:
            if g["unit"] != "percent" or g["metric"] != req["secondary_metric"]:
                continue
            if g["scope"] == "plan":
                num = sum(l["sec_num"] or 0 for l in funded_legs)
                den = sum(l["sec_den"] or 0 for l in funded_legs)
                if any(l["sec_den"] is None for l in funded_legs) or not den or not _ok(100.0 * num / den, g["op"], g["threshold"]):
                    bad.append(f"combined projected {g['metric']} fails {g['op']} {g['threshold']:g}")
            else:
                for l in funded_legs:
                    if l["sec_den"] is None or not _ok(100.0 * l["sec_num"] / l["sec_den"], g["op"], g["threshold"]):
                        bad.append(f"leg {l['ad_id']} projected {g['metric']} fails {g['op']} {g['threshold']:g}")
    # citations must exist and be visible at the cutoff
    for ref in json.loads(row["evidence_refs_json"]):
        src = ref.get("source_id")
        if src == cid:
            continue
        rec = ds.record_index.get(src)
        if rec is None:
            bad.append(f"citation {src} does not exist")
            continue
        if src.startswith("ab-test"):
            if any(r["reported_on"] > as_of for r in ds.ab_rows_by_comparison[src]):
                bad.append(f"citation {src} reported after as_of")
        elif rec.get("reported_on") and rec["reported_on"] > as_of:
            bad.append(f"citation {src} reported after as_of ({rec['reported_on']})")
        if src.startswith("ad-limit") and rec["effective_on"] > as_of:
            bad.append(f"citation {src} not effective until {rec['effective_on']}")
    for m in json.loads(row["decision_metrics_json"]):
        sid = (m.get("scope") or {}).get("scope_id")
        if sid not in case_scopes:
            bad.append(f"decision metric cites foreign scope {sid}")
    return bad



# ---------------------------------------------------------------- rationale checks
ASK_MARKERS = {  # evaluator's own evidence that an answer of each type is present
    "allocation": r"\b(Fund|Book|Hold|No budget)\b",
    "value": r"\bnet\b|\$",
    "planned_counts": r"\boutcomes?\b",
    "cushion": r"points of room|absorb|at worst",
    "bounds": r"at best .* at worst",
    "stress": r"would put",
    "spare_room": r"more\b|fills its|unallocated|no spend room",
    "order": r"in this order|Ranked|ranks first",
    "blockers": r"\bbut\b|held back|no spend room|came from|is out|failing|fails",
    "timing": r"\b(today|lands|deadline)\b",
    "test_feasibility": r"\btest\b",
    "comparison_result": r"completed test",
}
RATIONALE_MAX_WORDS = 100


def check_rationale(req: dict, row: dict, trace: dict) -> list[str]:
    """Independent checks of the rationale against the trace's answer facts."""
    text = row["rationale"]
    bad = []
    facts = trace.get("answer_facts", [])
    fact_text = " ".join(f["text"] for f in facts)
    allowed = {x for x in rationale_facts(fact_text)} | {f"n:{float(req['budget_usd']):g}", f"n:{float(req['secondary_limit_pct']):g}"}
    for x in sorted(rationale_facts(text) - allowed):
        bad.append(f"rationale states {x} that no answer fact supports")
    funded = set(re.findall(r"\b(ad_\d+) in ([^,;()]+?) with \$", text.split(". ")[0]))
    held = set(re.findall(r"\b(ad_\d+) in ([^,;()]+?) (?:is cheaper|would cost|had |is held back)", text))
    held |= {(a, n.strip()) for a, n in re.findall(r"\b(ad_\d+)'s \d+ outcomes came from ([^,;.]+)", text)}
    for a, n in sorted(funded & held):
        bad.append(f"rationale both funds and holds back {a} in {n}")
    for c in trace["reading"].get("ask_coverage", []):
        for t, ok in c["code_types"].items():
            if not ok:
                bad.append(f"ask not answered ({t}): {c['ask']}")
            elif not re.search(ASK_MARKERS[t], text):
                bad.append(f"ask marked answered ({t}) but the rationale shows no answer: {c['ask']}")
    if len(text.split()) > RATIONALE_MAX_WORDS:
        bad.append(f"rationale has {len(text.split())} words (max {RATIONALE_MAX_WORDS})")
    return bad


def check_optimality(req: dict, trace: dict) -> list[str]:
    """No single change to the plan improves it under the stated goal.

    Uses the trace's options (rates, values, fixed amounts) and declared caps,
    with its own feasibility arithmetic: (1) no budget is left while a divisible
    option still has room; (2) for priority goals, no better-ranked divisible
    option has room that a worse-ranked funded option is using; (3) for total
    goals, adding or swapping one all-or-nothing option does not raise the
    expected objective.
    """
    d = trace["decision"]
    opts = {o["id"]: o for o in d["options"]}
    caps = [c for c in trace["constraints"] if c["type"] == "cap"]
    cards = [c for c in trace["constraints"] if c["type"] == "cardinality"]
    allocs = d["allocations"]
    used = [sum(a["amount_usd"] for a in allocs if _member(c["members"], a["ad_id"], a["scope_id"])) for c in caps]
    unalloc = d["unallocated_usd"]
    booked = {a.get("option_id") for a in allocs}
    bad = []

    def slack(leg, exclude_leg=None):
        s = unalloc
        for i, c in enumerate(caps):
            if _member(c["members"], leg["ad_id"], leg["scope_id"]):
                if exclude_leg and _member(c["members"], exclude_leg["ad_id"], exclude_leg["scope_id"]):
                    continue
                s = min(s if exclude_leg is None else s, c["amount_usd"] - used[i])
        return s

    booking_cap = min([c["max"] for c in cards if c["unit_kind"] == "booking"], default=None)
    divisible = [o for o in opts.values() if o["kind"] == "divisible"]
    if booking_cap is None or len(booked) < booking_cap:
        for o in divisible:
            leg = o["legs"][0]
            if unalloc > 0.005 and slack(leg) > 0.005:
                bad.append(f"{o['id']} still has room {slack(leg):.2f} while {unalloc:.2f} is unallocated")
    if d["goal"] == "priority":
        funded = {a["option_id"]: a for a in allocs}
        for o in divisible:
            for j_id, a in funded.items():
                j = opts.get(j_id)
                if j is None or j["kind"] != "divisible" or o["rank"] >= j["rank"]:
                    continue
                leg = o["legs"][0]
                room = min([c["amount_usd"] - used[i] for i, c in enumerate(caps)
                            if _member(c["members"], leg["ad_id"], leg["scope_id"]) and not _member(c["members"], a["ad_id"], a["scope_id"])] or [float("inf")])
                if room > 0.005 and a["amount_usd"] > 0.005:
                    bad.append(f"better-ranked {o['id']} has room {room:.2f} that {j_id} is using")
        return bad

    rounding = next((c["rounding"] for c in trace["constraints"] if c["type"] == "projection"), None)
    net = req["objective"] == "net_value"

    def value(option_ids):
        tot = 0.0
        for oid in option_ids:
            for leg in opts[oid]["legs"]:
                amt = leg["amount_usd"] if opts[oid]["kind"] == "all_or_nothing" else next(
                    (a["amount_usd"] for a in allocs if a.get("option_id") == oid), 0.0)
                out = leg["outcomes"] if leg.get("fixed") else amt * leg["rate"]
                if rounding == "floor":
                    out = int(out + 1e-9)
                tot += out * leg["value"] - amt if net else out
        return tot

    def feasible(option_ids):
        spend = sum(l["amount_usd"] for oid in option_ids for l in opts[oid]["legs"] if opts[oid]["kind"] == "all_or_nothing")
        spend += sum(a["amount_usd"] for a in allocs if opts.get(a.get("option_id"), {}).get("kind") == "divisible")
        if spend > req["budget_usd"] + 0.005:
            return False
        if booking_cap is not None and len(option_ids) > booking_cap:
            return False
        for oid in option_ids:
            if any(x in option_ids for x in opts[oid].get("excludes", [])):
                return False
        for c in caps:
            tot = sum(l["amount_usd"] for oid in option_ids for l in opts[oid]["legs"]
                      if opts[oid]["kind"] == "all_or_nothing" and _member(c["members"], l["ad_id"], l["scope_id"]))
            tot += sum(a["amount_usd"] for a in allocs if opts.get(a.get("option_id"), {}).get("kind") == "divisible"
                       and _member(c["members"], a["ad_id"], a["scope_id"]))
            if tot > c["amount_usd"] + 0.005:
                return False
        gates = [g for g in trace["constraints"] if g["type"] == "metric_gate" and g["scope"] == "plan"]
        legs = [l for oid in option_ids for l in opts[oid]["legs"]]
        for g in gates:
            if not legs:
                continue
            if any(l.get("sec_den") is None for l in legs):
                return False
            rate = 100.0 * sum(l["sec_num"] for l in legs) / sum(l["sec_den"] for l in legs)
            if not _ok(rate, g["op"], g["threshold"]):
                return False
        return True

    discrete = [oid for oid, o in opts.items() if o["kind"] == "all_or_nothing"]
    current = sorted(oid for oid in booked if oid in opts and opts[oid]["kind"] == "all_or_nothing")
    base = value(current + [oid for oid in booked if oid in opts and opts[oid]["kind"] == "divisible"])
    for cand in discrete:
        if cand in current:
            continue
        for alt in [current + [cand]] + [[x for x in current if x != drop] + [cand] for drop in current]:
            if feasible(alt) and value(alt + [o for o in booked if o in opts and opts[o]["kind"] == "divisible"]) > base + 1e-6:
                bad.append(f"booking {sorted(alt)} would raise the expected objective above {base:.2f}")
    if net and base < -1e-6:
        bad.append(f"plan has negative expected net value {base:.2f}; leaving the budget unallocated is better")
    return bad



def _mmss(text: str) -> list[tuple[float, float]]:
    out = []
    for a, b, c, d in re.findall(r"(\d{2}):(\d{2}(?:\.\d+)?)\s*[–-]\s*(\d{2}):(\d{2}(?:\.\d+)?)", text or ""):
        out.append((int(a) * 60 + float(b), int(c) * 60 + float(d)))
    return out


def check_judgement(ds: Dataset, req: dict, row: dict) -> list[str]:
    """Independent checks on model-written items in the row (creative recommendations
    and proposed tests): client ads only, cited sources exist in the case and are visible
    at as_of, video windows inside the ad's reported segments, copy quotes real, and a
    proposed test names two arms, what varies, what is fixed and the secondary limit."""
    bad, as_of = [], req["as_of"]
    client_ads = {a for a, r in ds.ads.items() if r["campaign_id"] == req["campaign_id"] and r["ad_source"] == "campaign"}
    cited = {r["source_id"] for r in json.loads(row["evidence_refs_json"])}
    seg_end = defaultdict(float)
    seg_ids = {}
    for did, ss in ds.segments_by_delivery.items():
        ad = ds.delivery_by_id[did]["ad_id"]
        for x in ss:
            if x["reported_on"] <= as_of:
                seg_end[ad] = max(seg_end[ad], x["segment_end_ms"] / 1000)
                seg_ids[x["segment_report_id"]] = ad
    for r in json.loads(row["creative_recommendations_json"]):
        ad = r.get("ad_variant_id")
        if ad is not None and ad not in client_ads:
            bad.append(f"creative recommendation for {ad}, which is not a client ad of {req['campaign_id']}")
        sid = r.get("source_id")
        if sid and sid not in cited:
            bad.append(f"creative source {sid} is not in evidence_refs")
        if sid and sid.startswith("video-segment") and sid not in seg_ids:
            bad.append(f"creative source {sid} is not a segment report visible at {as_of}")
        for a, b in _mmss(r.get("reference")):
            if ad not in seg_end or not (0 <= a < b <= seg_end[ad] + 0.05):
                bad.append(f"video window {r['reference']} is outside {ad}'s reported segments")
    limit = float(req["secondary_limit_pct"])
    for c in json.loads(row["comparisons_json"]):
        if c.get("status") != "proposed":
            continue
        if len(c.get("arms", [])) != 2 or not c.get("varied") or not c.get("held_fixed"):
            bad.append("proposed test lacks two arms, a varied element or held-fixed items")
        pcts = [float(x) for x in re.findall(r"(\d+(?:\.\d+)?)\s*%", c.get("decision_rule", ""))]
        if not any(abs(x - limit) < 1e-6 for x in pcts):
            bad.append("proposed test decision rule does not name the secondary limit")
        if "estimated_cost_usd" in c and c["fits_budget"] != (c["available_for_test_usd"] + 1e-9 >= c["estimated_cost_usd"]):
            bad.append("proposed test fits_budget disagrees with its cost and the money available")
    return bad


def run_scored(ds: Dataset, output: Path, requests: Path, trace_dir: Path, out_md: Path) -> int:
    reqs = read_requests(requests)
    problems, rows = check_contract(output, reqs)
    selftest = validator_selftest(ds)
    verdicts, traces = {}, {}
    for req in reqs:
        tpath = trace_dir / f"{req['case_id']}.json"
        traces[req["case_id"]] = json.loads(tpath.read_text(encoding="utf-8")) if tpath.exists() else None
        row = rows.get(req["case_id"])
        if row is None:
            verdicts[req["case_id"]] = ["missing row"]
            continue
        v = check_case(ds, req, row, traces[req["case_id"]])
        if traces[req["case_id"]] is None:
            v.append("missing trace")
        else:
            v += [f"optimality: {x}" for x in check_optimality(req, traces[req["case_id"]])]
            v += [f"rationale: {x}" for x in check_rationale(req, row, traces[req["case_id"]])]
        v += [f"judgement: {x}" for x in check_judgement(ds, req, row)]
        from judge.guard import output_problems
        v += [f"security: {x} in {k}" for k in COLUMNS if k != "case_id" for x in output_problems(row[k])
              if not (k == "evidence_refs_json" and "url" in x)]
        verdicts[req["case_id"]] = v

    kinds, ctypes, flags, rules = Counter(), Counter(), Counter(), Counter()
    unexplained, needs_model, dropped, reader_problems = [], [], [], []
    for cid, t in traces.items():
        if t is None:
            continue
        rd = t["reading"]
        kinds.update(st["kind"] for st in rd["statements"])
        ctypes.update(c["type"] for c in t["constraints"])
        flags.update(f.split(":", 1)[0] for f in t["needs_judgement"])
        rules.update(t["decision"]["rules_applied"])
        unexplained += [(cid, u["value"]) for u in rd["number_audit"]["unexplained"]]
        needs_model += [(cid, s) for s in rd["needs_model_reading"]]
        dropped += [(cid, d["type"], "; ".join(d["problems"])) for d in rd["dropped"]]
        reader_problems += [(cid, p) for p in rd["problems"]]

    n_fail = sum(1 for v in verdicts.values() if v)
    funded = sum(1 for r in rows.values() if r["allocations_json"] != "[]")
    lines = ["# Scored-run checks: output contract, constraints and optimality", "",
             f"Generated by `python3 code/evaluation/main.py scored` on `{output.name}` ({len(rows)} records, {funded} with allocations).", "",
             "## Output contract", ""]
    lines += [f"- {p}" for p in problems] or ["- PASS: exact header, one record per scored case_id, compact JSON arrays of objects, UTF-8, LF line endings."]
    lines += ["", "## Validator self-test", ""]
    lines += [f"- FAIL: {x}" for x in selftest] or ["- PASS: seeded bad constraints (a number not in its sentence, a foreign ad, an unknown metric) are rejected."]
    lines += ["", "## Constraints and optimality", "",
              "Per case: raw-data checks (budget, eligible case scopes, campaign ads with history, scope caps, latest effective ad "
              "limits, all-or-nothing notes, settled evidence, the secondary limit, citations visible at `as_of`), one checker per "
              "declared constraint type (cap, booking unit, cardinality, evidence threshold, metric gate, value term, supplement, "
              "supplied option), each constraint re-validated against its source text, a no-single-improvement optimality check, and "
              "rationale checks (every number traced to an answer fact, every code-type ask answered, no contradictions, length).", "",
              f"**{len(verdicts) - n_fail}/{len(verdicts)} cases pass.**", ""]
    if n_fail:
        lines += ["| case_id | violations |", "| --- | --- |"]
        lines += [f"| {c} | {'; '.join(v)} |" for c, v in verdicts.items() if v]
    lines += ["", "## Reading the free text", "",
              f"- Numbers in questions not explained by data, text or a statement: {len(unexplained)}.",
              f"- Sentences routed to the fallback reader (`needs_model_reading`): {len(needs_model)}.",
              f"- Constraints dropped by the validator: {len(dropped)}.",
              f"- Reader problems (unresolved phrases, disagreeing statements): {len(reader_problems)}."]
    lines += [f"  - {c}: {u}" for c, u in unexplained[:30]]
    lines += [f"  - {c}: {s}" for c, s in needs_model[:30]]
    lines += [f"  - {c} {t}: {p}" for c, t, p in dropped[:30]]
    lines += [f"  - {c}: {p}" for c, p in reader_problems[:30]]
    ask_code, ask_model, ask_none = Counter(), Counter(), 0
    for t in traces.values():
        for c in (t or {}).get("reading", {}).get("ask_coverage", []):
            ask_code.update(k for k, ok in c["code_types"].items() if ok)
            ask_model.update(c["model_types"])
            ask_none += not c["code_types"] and not c["model_types"]
    words = sorted(len(r["rationale"].split()) for r in rows.values())
    lines += ["", "## What the questions ask", "",
              f"- Asks answered by code facts in the rationale, by type: " + ", ".join(f"{k} {n}" for k, n in ask_code.most_common()) + ".",
              f"- Asks left for the model layer (flagged `model_ask` with the facts attached): " + ", ".join(f"{k} {n}" for k, n in ask_model.most_common()) + ".",
              f"- Asks with no recognised type (`needs_model_writing`): {ask_none}.",
              f"- Rationale length: median {words[len(words) // 2]} words, longest {words[-1]} (limit {RATIONALE_MAX_WORDS}).",
              "- Each rationale is also checked for numbers or dates no answer fact supports, and for a placement that is both funded and held back."]
    lines += ["", "| Statement kind | Count |", "| --- | --- |"] + [f"| {k} | {n} |" for k, n in kinds.most_common()]
    lines += ["", "| Constraint type | Count |", "| --- | --- |"] + [f"| {k} | {n} |" for k, n in ctypes.most_common()]
    lines += ["", "## Rules used across the run", "", "| Rule | Cases |", "| --- | --- |"]
    lines += [f"| {r} | {n} |" for r, n in sorted(rules.items(), key=lambda kv: int(kv[0][1:]))]
    lines += ["", "## Left for the judgement layer", "", "| Flag | Cases |", "| --- | --- |"]
    lines += [f"| {f} | {n} |" for f, n in flags.most_common()]
    lines += ["", "## Per-case verdicts", "", "| case_id | verdict |", "| --- | --- |"]
    lines += [f"| {c} | {'FAIL' if v else 'PASS'} |" for c, v in verdicts.items()]
    out_md.write_text("\n".join(lines) + "\n", encoding="utf-8")
    jstat = write_evaluation(EVAL_DIR / "evaluation.md", reqs, rows, traces, verdicts, output.name)

    print(f"scored: contract problems {len(problems)}; validator self-test {'PASS' if not selftest else 'FAIL'}; "
          f"cases passing {len(verdicts) - n_fail}/{len(verdicts)}; {funded} plans with allocations; "
          f"unexplained numbers {len(unexplained)}; needs_model_reading {len(needs_model)}; dropped {len(dropped)}; "
          f"reader problems {len(reader_problems)}; judgement {jstat}")
    for p in problems[:20] + selftest:
        print("  ", p)
    for c, v in verdicts.items():
        for x in v:
            print(f"  {c}: {x}")
    for c, u in unexplained[:40]:
        print(f"  unexplained {c}: {u}")
    for c, p in reader_problems[:20]:
        print(f"  reader {c}: {p}")
    for c, t, p in dropped[:20]:
        print(f"  dropped {c} {t}: {p}")
    print(f"report: {out_md}")
    return 0 if not problems and not n_fail and not selftest else 1


def _evidence_line(row: dict, trace: dict) -> str:
    refs = json.loads(row["evidence_refs_json"])
    hidden = sum(len(m["hidden_by_cutoff"]) for m in trace["metric_rows"])
    scopes = len(trace["evidence"]["scopes"])
    kinds = Counter(r["source_id"].rsplit("_", 1)[0] for r in refs)
    return (f"{len(refs)} sources cited (" + ", ".join(f"{k} {n}" for k, n in sorted(kinds.items())) + f") from {scopes} case scopes; "
            f"{hidden} reports after as_of left out.")


def _reasoning_line(row: dict, trace: dict) -> str:
    rows = trace["metric_rows"]
    parts = [f"metrics for {len(rows)} ad-scope rows recomputed from raw outcome and secondary reports"]
    an = [c for c in json.loads(row["comparisons_json"]) if c.get("status") == "analyzed"]
    if an:
        parts.append(f"{len(an)} completed comparison(s) analyzed")
    recs = json.loads(row["creative_recommendations_json"])
    if recs:
        parts.append(f"{len(recs)} creative recommendation(s), each tied to a cited source"
                     + (" with a checked video window" if any(_mmss(r.get("reference")) for r in recs) else ""))
    pr = [c for c in json.loads(row["comparisons_json"]) if c.get("status") == "proposed"]
    for c in pr:
        cost = (f", cost ${c['estimated_cost_usd']:g} vs ${c['available_for_test_usd']:g} available ("
                + ("fits" if c["fits_budget"] else "does not fit") + ")") if "estimated_cost_usd" in c else ""
        parts.append(f"proposed test varies {c['varied'][0]!r} and holds {len(c['held_fixed'])} items fixed{cost}")
    j = trace.get("judgement", {})
    if j.get("creative_gates"):
        parts.append("creative condition failed for " + ", ".join(g["members"]["ads"][0] for g in j["creative_gates"])
                     + (" (allocation changed)" if j.get("allocation_changed") else ""))
    if j.get("rejected"):
        parts.append(f"{len(j['rejected'])} model item(s) rejected by code checks")
    return "; ".join(parts) + "."


def _decision_line(req: dict, row: dict) -> str:
    al = json.loads(row["allocations_json"])
    spent = sum(float(a["allocation_usd"]) for a in al)
    m = json.loads(row["decision_metrics_json"])
    sec = [x for x in m if x.get("secondary_metric") or x.get("secondary_status")]
    return (f"${spent:g} of ${req['budget_usd']:g} to {len(al)} eligible placement(s), ${float(row['unallocated_budget_usd']):g} unallocated; "
            f"funded rows checked against the {req['secondary_limit_pct']:g}% {req['secondary_metric']} limit.")


def write_evaluation(path: Path, reqs: list[dict], rows: dict, traces: dict, verdicts: dict, output_name: str) -> str:
    status = Counter((traces.get(r["case_id"]) or {}).get("judgement", {}).get("status", "missing") for r in reqs)
    changed = [r["case_id"] for r in reqs if (traces.get(r["case_id"]) or {}).get("judgement", {}).get("allocation_changed")]
    n_pass = sum(1 for v in verdicts.values() if not v)
    lines = ["# Evaluation: one verdict per scored case", "",
             f"Generated by `python3 code/evaluation/main.py scored` from `{output_name}` and the traces in `code/traces/scored/`.", "",
             "Each case is reviewed from evidence retrieval to the recommendation:", "",
             "- **Evidence**: the brief and records come from the case's own scopes and campaign, every cited source exists and was "
             "reported by `as_of`, and later reports are left out.",
             "- **Reasoning**: metrics are recomputed from raw rows by the evaluator's own helpers; each declared constraint is "
             "re-validated against its source sentence; model-written creative claims must use client ads, cite a source in the case "
             "and keep video windows inside the reported segments; a proposed test needs two arms, one varied element, fixed items, "
             "a decision rule naming the secondary limit, and code-computed cost and fit when prices are given.",
             "- **Decision**: the budget reconciles, every funded placement is eligible and passes the secondary limit, caps, booking "
             "units and creative gates hold, no single change improves the client's objective, and the rationale's numbers trace "
             "to computed facts.", "",
             f"**{n_pass}/{len(verdicts)} cases pass.** Judgement layer status: " + ", ".join(f"{k} {v}" for k, v in sorted(status.items()))
             + f". Allocations changed by a failed creative condition: {', '.join(changed) if changed else 'none'}.", "",
             "| case_id | verdict | evidence | reasoning | decision | violations |", "| --- | --- | --- | --- | --- | --- |"]
    for r in reqs:
        cid = r["case_id"]
        row, t = rows.get(cid), traces.get(cid)
        if row is None or t is None:
            lines.append(f"| {cid} | FAIL | missing | missing | missing | missing row or trace |")
            continue
        v = verdicts[cid]
        lines.append(f"| {cid} | {'FAIL' if v else 'PASS'} | {_evidence_line(row, t)} | {_reasoning_line(row, t)} | "
                     f"{_decision_line(r, row)} | {'; '.join(v).replace('|', '/') if v else 'none'} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return ", ".join(f"{k} {v}" for k, v in sorted(status.items())) + f"; allocation changes {len(changed)}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", nargs="?", choices=["gold", "scored", "all"], default="all")
    ap.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    ap.add_argument("--output", type=Path, default=REPO_ROOT / "output.csv")
    ap.add_argument("--requests", type=Path, default=DEFAULT_DATASET / "marketing_requests.csv")
    ap.add_argument("--trace-dir", type=Path, default=CODE_DIR / "traces" / "scored")
    args = ap.parse_args(argv)
    ds = Dataset(args.dataset)
    rc = 0
    if args.mode in ("gold", "all"):
        rc |= run_gold(ds, EVAL_DIR / "sample_checklist.md")
    if args.mode in ("scored", "all"):
        rc |= run_scored(ds, args.output, args.requests, args.trace_dir, EVAL_DIR / "scored_checks.md")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
