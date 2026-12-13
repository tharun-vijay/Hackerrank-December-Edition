"""The judgement packet: what the model sees for one case.

Everything comes from the code layer's own results (request, asks, answer facts,
decision, evidence) plus the creatives. The packet text is deterministic, so its
hash is a stable cache key.
"""
from __future__ import annotations

import json

from planner.data import Dataset
from planner.evidence import natural_key

from .media import frame_times, image_block, video_frames

MAX_IMAGES = 4
MAX_VIDEOS = 2


def needs_judgement(asks: list[dict], evidence: dict, decision: dict, test_budget: dict | None) -> list[str]:
    """Why this case goes to the model (empty: the code layer is enough)."""
    why = []
    if any(a["model_types"] for a in asks):
        why.append("model_ask")
    if any(e["pair"].get("ad_limit") and e["pair"]["ad_limit"].get("condition_note") and not e["excluded_because"]
           for e in decision["metric_rows"]):
        why.append("creative_condition")
    if evidence["references"]:
        why.append("reference_delivery")
    if test_budget:
        why.append("test_pricing")
    return why


def _pair_summary(e: dict, labels: dict, funded: dict) -> dict:
    p, s = e["pair"], e["secondary"]
    row = {"ad_id": p["ad_id"], "scope_id": p["scope_id"], "where": labels[p["scope_id"]], "eligible": p["eligible"],
           "spend_usd": p["spend_usd"], "outcomes": p["outcomes"], "outcome_status": p["outcome_status"],
           "secondary": {"value_pct": s.get("value"), "status": s["status"], "numerator": p["sec_numerator"],
                         "denominator": p["sec_denominator"], "settles_on": p.get("sec_settles_on")},
           "funded_usd": funded.get((p["ad_id"], p["scope_id"])),
           "excluded_because": [r.split(" ", 1)[1] for r in e["excluded_because"]],
           "delivery_ids": p["delivery_ids"]}
    if p.get("funnel"):
        row["funnel"] = p["funnel"]
    lim = p.get("ad_limit")
    if lim:
        row["ad_limit"] = {"limit_id": lim["limit_id"], "max_spend_usd": lim["max_spend_usd"], "note": lim["reason"],
                           "has_creative_condition": bool(lim.get("condition_note"))}
    if p["measurement_notes"]:
        row["measurement_notes"] = [n["text"] for n in p["measurement_notes"]]
    return row


def build(ds: Dataset, req: dict, asks: list[dict], facts: list[dict], evidence: dict, decision: dict,
          rationale: str, test_budget: dict | None, labels: dict) -> tuple[str, list[dict], dict]:
    """Return (packet_text, media content blocks, index of what the packet contains)."""
    funded = {(a["ad_id"], a["scope_id"]): a["amount_usd"] for a in decision["allocations"]}
    rows = sorted(decision["metric_rows"], key=lambda e: (natural_key(e["pair"]["scope_id"]), natural_key(e["pair"]["ad_id"])))
    ads_in_play = []
    for e in sorted(rows, key=lambda e: (-(funded.get((e["pair"]["ad_id"], e["pair"]["scope_id"])) or 0), e["excluded_because"] != [],
                                         -(e["pair"]["outcomes"] or 0))):
        if e["pair"]["ad_id"] not in ads_in_play:
            ads_in_play.append(e["pair"]["ad_id"])
    ads = []
    for ad in ads_in_play:
        a = ds.ads[ad]
        ads.append({"ad_id": ad, "brand": a["brand"], "source": a["ad_source"], "copy": a["ad_copy"], "cta": a["cta"],
                    "media": a["media_path"], "media_type": "video" if (a["media_path"] or "").endswith(".mp4") else "image"})
    segs = {}
    for did, ss in evidence.get("video_segments", {}).items():
        d = ds.delivery_by_id[did]
        segs[did] = {"ad_id": d["ad_id"], "segments": [
            {"segment_report_id": s["segment_report_id"], "from": f"{s['segment_start_ms'] / 1000:.2f}s", "to": f"{s['segment_end_ms'] / 1000:.2f}s",
             "playbacks_at_start": s["playbacks_at_start"], "playbacks_at_end": s["playbacks_at_end"], "cta_clicks": s["cta_clicks"]}
            for s in sorted(ss, key=lambda s: s["segment_start_ms"])]}
    comps = []
    for c in evidence["comparisons"]:
        comps.append({"comparison_id": c["comparison_id"], "visible_at_cutoff": c["visible"], "arms": [
            {"arm_id": a["arm_id"], "ad_ids": a["ad_ids"], "scope_ids": a["scope_ids"], "changed_element": a["changed_element"],
             "held_fixed": a["held_fixed_text"], "assignment": a["assignment_method"], "spend_usd": a["spend_usd"],
             "outcomes": a["outcomes"], "secondary": {"numerator": a["sec_numerator"], "denominator": a["sec_denominator"],
                                                     "status": a["sec_status"]}} for a in c["arms"]]})
    packet = {
        "case": {k: req[k] for k in ("case_id", "campaign_id", "as_of", "decision_deadline", "budget_usd", "objective", "success_event",
                                    "outcome_value_usd", "incentive_cost_usd", "secondary_metric", "secondary_operator", "secondary_limit_pct")},
        "question": req["question"],
        "brief": evidence["brief"]["text"] if isinstance(evidence.get("brief"), dict) else evidence.get("brief"),
        "judgement_wanted": sorted({t for a in asks for t in a["model_types"]}),
        "asks": [{"ask_number": i, "ask": a["source_text"], "code_answers": a["code_types"], "needs_judgement": a["model_types"]}
                 for i, a in enumerate(asks, 1)],
        "code_decision": {"allocations": [{"ad_id": a["ad_id"], "scope_id": a["scope_id"], "where": labels[a["scope_id"]],
                                           "amount_usd": a["amount_usd"]} for a in decision["allocations"]],
                          "unallocated_usd": decision["unallocated_usd"], "rationale": rationale},
        "facts": [f["text"] for f in facts if f["priority"] <= 5 and f["kind"] not in ("stress_detail",)],
        "ads": ads,
        "placements": [_pair_summary(e, labels, funded) for e in rows],
        "video_segments": segs,
        "comparisons": comps,
        "reference_deliveries": evidence["references"],
        "test_budget": test_budget,
    }
    text = json.dumps(packet, ensure_ascii=False, sort_keys=True, indent=1, default=str)

    media: list[dict] = []
    shown = {"images": [], "frames": []}
    n_img = n_vid = 0
    for a in ads:
        if not a["media"]:
            continue
        path = ds.dir / a["media"]
        if not path.exists():
            continue
        if a["media_type"] == "image" and n_img < MAX_IMAGES:
            media += [{"type": "text", "text": f"Creative for {a['ad_id']} ({a['media']}):"}, image_block(path)]
            shown["images"].append(a["ad_id"])
            n_img += 1
        elif a["media_type"] == "video" and n_vid < MAX_VIDEOS:
            ad_segs = [s for d in segs.values() if d["ad_id"] == a["ad_id"] for s in d["segments"]]
            times = frame_times([{"segment_start_ms": float(s["from"][:-1]) * 1000} for s in ad_segs])
            frames = video_frames(path, times)
            for t, f in frames:
                media += [{"type": "text", "text": f"Frame of {a['ad_id']}'s video ({a['media']}) at {t:.2f}s"
                           + (" (opening)" if t == 0 else " (start of a reported segment)") + ":"}, image_block(f)]
            if frames:
                shown["frames"].append({"ad_id": a["ad_id"], "times": [round(t, 2) for t, _ in frames]})
                n_vid += 1
    return text, media, {"packet": packet, "shown": shown}
