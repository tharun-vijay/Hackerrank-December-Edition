"""Gather the evidence visible at a request's ``as_of`` cutoff.

Rules implemented here (see POLICIES.md):
  R1  a record counts only if ``reported_on <= as_of``; ad limits also need
      ``effective_on <= as_of``. Per (delivery, event) and (delivery, metric)
      the latest visible snapshot wins; a snapshot with a null count is pending.
  R2  only eligible scopes of the case are fundable; ineligible scopes are kept
      in the trace with their metrics so the exclusion can be explained.
"""
from __future__ import annotations

import re
from collections import defaultdict

from .data import Dataset
from .statements import read_definition


def natural_key(record_id: str):
    """Sort 'ad_9' before 'ad_10'."""
    m = re.match(r"(.*?)(\d+)$", record_id or "")
    return (m.group(1), int(m.group(2))) if m else (record_id, 0)


def latest_visible(rows: list[dict], as_of: str) -> tuple[dict | None, list[dict]]:
    """Return (latest snapshot with reported_on <= as_of, rows hidden by the cutoff)."""
    visible = [r for r in rows if r["reported_on"] <= as_of]
    hidden = [r for r in rows if r["reported_on"] > as_of]
    if not visible:
        return None, hidden
    best = max(visible, key=lambda r: (r["reported_on"], natural_key(r.get("report_id") or "")))
    return best, hidden


# ---------------------------------------------------------------- ad limits
def applicable_limit(ds: Dataset, scope_id: str, ad_id: str, as_of: str) -> tuple[dict | None, list[dict]]:
    """Latest limit note reported and effective by the cutoff (the generic
    validity rule in constraints.latest_effective), plus the ones set aside."""
    from .constraints import latest_effective
    from .statements import read_limit_note
    rows = [{**l, "source_id": l["limit_id"]} for l in ds.limits_by_scope.get(scope_id, []) if l["ad_id"] == ad_id]
    chosen, aside = latest_effective(rows, as_of, lambda r: (r["scope_id"], r["ad_id"]))
    best = chosen.get((scope_id, ad_id))
    set_aside = [{"limit_id": l["limit_id"], "max_spend_usd": l["max_spend_usd"], "why": l["why"]} for l in aside]
    if best is None:
        return None, set_aside
    facts = read_limit_note(best)
    out = {k: best[k] for k in ("limit_id", "scope_id", "ad_id", "max_spend_usd", "remaining_capacity", "effective_on", "reported_on", "reason")}
    out.update(facts)
    temporal = {"superseded", "future"} & set(facts["classes"])
    if temporal:
        out["temporal_word_conflict"] = f"note reads {sorted(temporal)} but its dates make it the current limit"
    return out, set_aside


# ---------------------------------------------------------------- pair metrics
def pair_evidence(ds: Dataset, req: dict, scope: dict, ad_id: str, deliveries: list[dict]) -> dict:
    """Pool every delivery of one ad in one scope into primary/secondary evidence."""
    as_of = req["as_of"]
    event, metric = req["success_event"], req["secondary_metric"]
    spend = sum(d["spend_usd"] for d in deliveries)
    outcomes, out_status, out_reports, hidden = 0, "confirmed", [], []
    num, den, sec_status, sec_reports, sec_settles, sec_pending_den = 0, 0, "confirmed", [], [], []
    notes = []
    for d in deliveries:
        o, h = latest_visible([r for r in ds.outcomes_by_delivery.get(d["delivery_id"], []) if r["event"] == event], as_of)
        hidden += [r["report_id"] for r in h]
        if o is None:
            out_status = "unavailable" if out_status == "confirmed" else out_status
        else:
            out_reports.append(o)
            if o["measurement_definition"]:
                notes.append({"report_id": o["report_id"], "text": o["measurement_definition"],
                              "tags": read_definition(o["measurement_definition"])})
            if o["count"] is None:
                out_status = "pending"
            else:
                outcomes += o["count"]
        s, h = latest_visible([r for r in ds.secondary_by_delivery.get(d["delivery_id"], []) if r["metric"] == metric], as_of)
        hidden += [r["report_id"] for r in h]
        if s is None:
            sec_status = "unavailable" if sec_status == "confirmed" else sec_status
        else:
            sec_reports.append(s)
            if s["numerator"] is None:
                sec_status = "pending"
                sec_pending_den.append(s["denominator"])
                if s["settles_on"]:
                    sec_settles.append(s["settles_on"])
            elif not s["denominator"]:
                sec_status = "unavailable"
            else:
                num += s["numerator"]
                den += s["denominator"]
    if out_status != "confirmed":
        outcomes = None
    rate = None
    if sec_status == "confirmed":
        rate = 100.0 * num / den
    else:
        num = den = None
    funnel: dict[str, int] = defaultdict(int)
    for d in deliveries:
        rows = [r for r in ds.outcomes_by_delivery.get(d["delivery_id"], []) if r["stage"] == "funnel"]
        for fe in sorted({r["event"] for r in rows}):
            snap, _ = latest_visible([r for r in rows if r["event"] == fe], as_of)
            if snap and snap["count"] is not None:
                funnel[fe] += snap["count"]
    return {
        "ad_id": ad_id,
        "scope_id": scope["scope_id"],
        "eligible": bool(scope["eligible"]),
        "delivery_ids": [d["delivery_id"] for d in deliveries],
        "pooled": len(deliveries) > 1,
        "spend_usd": spend,
        "impressions": sum(d["impressions"] for d in deliveries),
        "clicks": sum(d["clicks"] for d in deliveries),
        "outcomes": outcomes,
        "outcome_status": out_status,
        "outcome_report_ids": [r["report_id"] for r in out_reports],
        "measurement_notes": notes,
        "sec_numerator": num,
        "sec_denominator": den,
        "sec_rate_pct": rate,
        "sec_status": sec_status,
        "sec_report_ids": [r["report_id"] for r in sec_reports],
        "sec_settles_on": max(sec_settles) if sec_settles else None,
        "sec_pending_denominator": sec_pending_den[0] if len(sec_pending_den) == 1 and len(deliveries) == 1 else None,
        "extra_metrics": extra_metric_snapshots(ds, as_of, deliveries, metric),
        "hidden_report_ids": sorted(hidden, key=natural_key),
        "funnel": dict(funnel),
        "ad_source": ds.ads.get(ad_id, {}).get("ad_source"),
        "media_path": ds.ads.get(ad_id, {}).get("media_path"),
    }


def extra_metric_snapshots(ds: Dataset, as_of: str, deliveries: list[dict], primary_metric: str) -> dict:
    """Latest visible snapshot of every other secondary metric on these deliveries."""
    out: dict[str, dict] = {}
    for d in deliveries:
        rows = ds.secondary_by_delivery.get(d["delivery_id"], [])
        for metric in sorted({r["metric"] for r in rows} - {primary_metric}):
            snap, _ = latest_visible([r for r in rows if r["metric"] == metric], as_of)
            if snap is None:
                continue
            cur = out.setdefault(metric, {"numerator": 0, "denominator": 0, "status": "confirmed", "report_ids": []})
            cur["report_ids"].append(snap["report_id"])
            if snap["numerator"] is None:
                cur["status"] = "pending"
            elif cur["status"] == "confirmed":
                cur["numerator"] += snap["numerator"]
                cur["denominator"] += snap["denominator"] or 0
    return out


def _group_by_ad(deliveries: list[dict]) -> dict[str, list[dict]]:
    g: dict[str, list[dict]] = defaultdict(list)
    for d in deliveries:
        g[d["ad_id"]].append(d)
    return g


def comparison_evidence(ds: Dataset, req: dict, case_delivery_ids: set[str]) -> list[dict]:
    """Completed A/B comparisons whose arms ran in this case's scopes."""
    as_of = req["as_of"]
    comps = sorted({r["comparison_id"] for d in case_delivery_ids for r in ds.ab_rows_by_delivery.get(d, [])}, key=natural_key)
    out = []
    for cid in comps:
        rows = ds.ab_rows_by_comparison[cid]
        visible = all(r["reported_on"] <= as_of for r in rows)
        arms = defaultdict(list)
        for r in rows:
            arms[r["arm_id"]].append(r)
        arm_out = []
        for arm_id in sorted(arms, key=natural_key):
            arm_rows = arms[arm_id]
            dels = [ds.delivery_by_id[r["delivery_id"]] for r in arm_rows]
            scope = ds.scope_by_id[dels[0]["scope_id"]]
            ev = pair_evidence(ds, req, scope, dels[0]["ad_id"], dels)
            ev["arm_id"] = arm_id
            ev["ad_ids"] = sorted({d["ad_id"] for d in dels}, key=natural_key)
            ev["scope_ids"] = sorted({d["scope_id"] for d in dels}, key=natural_key)
            ev["changed_element"] = arm_rows[0]["changed_element"]
            ev["held_fixed_text"] = arm_rows[0]["held_fixed"]
            ev["assignment_method"] = arm_rows[0]["assignment_method"]
            arm_out.append(ev)
        out.append({
            "comparison_id": cid,
            "reported_on": max(r["reported_on"] for r in rows),
            "visible": visible,
            "arms": arm_out,
        })
    return out


def reference_evidence(ds: Dataset, req: dict, delivery_id: str) -> dict:
    """Facts about a named reference delivery, for the comparability check."""
    d = ds.delivery_by_id.get(delivery_id)
    if d is None:
        return {"delivery_id": delivery_id, "found": False}
    scope = ds.scope_by_id[d["scope_id"]]
    ad = ds.ads.get(d["ad_id"], {})
    events = sorted({(r["event"], r["stage"]) for r in ds.outcomes_by_delivery.get(delivery_id, []) if r["reported_on"] <= req["as_of"]})
    ev = pair_evidence(ds, req, scope, d["ad_id"], [d])
    return {
        "delivery_id": delivery_id,
        "found": True,
        "scope_id": scope["scope_id"],
        "scope_case_id": scope["case_id"],
        "same_case": scope["case_id"] == req["case_id"],
        "scope_eligible": scope["eligible"],
        "ad_id": d["ad_id"],
        "ad_source": ad.get("ad_source"),
        "brand": ad.get("brand"),
        "delivery_date": d["delivery_date"],
        "visible_events": [f"{e} ({s})" for e, s in events],
        "has_success_event": any(e == req["success_event"] for e, _ in events),
        "metrics": ev,
        "measurement_definitions": [
            f'{r["report_id"]}: {r["measurement_definition"]}'
            for r in ds.outcomes_by_delivery.get(delivery_id, [])
            if r["measurement_definition"] and r["reported_on"] <= req["as_of"]
        ],
    }


def gather(ds: Dataset, req: dict, reference_ids: list[str]) -> dict:
    """Everything the policy needs for one request, all filtered at the cutoff."""
    as_of = req["as_of"]
    scopes = sorted(ds.scopes_by_case.get(req["case_id"], []), key=lambda s: natural_key(s["scope_id"]))
    pairs, case_delivery_ids, limits = [], set(), {}
    for scope in scopes:
        deliveries = ds.deliveries_by_scope.get(scope["scope_id"], [])
        case_delivery_ids |= {d["delivery_id"] for d in deliveries}
        for ad_id, dels in sorted(_group_by_ad(deliveries).items(), key=lambda kv: natural_key(kv[0])):
            ev = pair_evidence(ds, req, scope, ad_id, sorted(dels, key=lambda d: d["delivery_date"]))
            ev["scope_cap_usd"] = scope["max_spend_usd"]
            ev["ad_limit"], ev["ad_limits_set_aside"] = applicable_limit(ds, scope["scope_id"], ad_id, as_of)
            pairs.append(ev)
        # limits for ads that never delivered in this scope (still worth tracing)
        for l in ds.limits_by_scope.get(scope["scope_id"], []):
            limits.setdefault(scope["scope_id"], set()).add(l["ad_id"])
    delivered = {(p["scope_id"], p["ad_id"]) for p in pairs}
    undelivered_limits = sorted(
        [{"scope_id": s, "ad_id": a} for s, ads in limits.items() for a in ads if (s, a) not in delivered],
        key=lambda x: (natural_key(x["scope_id"]), natural_key(x["ad_id"])),
    )
    segments = {}
    for did in sorted(case_delivery_ids, key=natural_key):
        segs = [s for s in ds.segments_by_delivery.get(did, []) if s["reported_on"] <= as_of]
        if segs:
            segments[did] = segs
    return {
        "case_id": req["case_id"],
        "as_of": as_of,
        "brief": ds.briefs.get(req["campaign_id"], {}).get("path"),
        "scopes": [{k: s[k] for k in ("scope_id", "country", "region", "audience", "platform", "channel", "device", "os", "language", "age_band", "eligible", "max_spend_usd")} for s in scopes],
        "pairs": pairs,
        "undelivered_limits": undelivered_limits,
        "comparisons": comparison_evidence(ds, req, case_delivery_ids),
        "video_segments": segments,
        "references": [reference_evidence(ds, req, d) for d in reference_ids],
    }
