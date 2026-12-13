"""Read-only access to the kickoff dataset.

Every SQLite file is opened with ``mode=ro`` and loaded into memory once, then
indexed by the keys the planner joins on. Nothing in ``dataset/`` is written.
"""
from __future__ import annotations

import csv
import re
import sqlite3
from collections import defaultdict
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DATASET = REPO_ROOT / "dataset"

TABLES = [
    "ads",
    "case_scopes",
    "delivery_report",
    "outcome_reports",
    "secondary_reports",
    "ad_limits",
    "ab_tests",
    "video_segment_metrics",
]


def _load_table(dataset_dir: Path, name: str) -> list[dict]:
    uri = (dataset_dir / f"{name}.sqlite").resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    try:
        con.row_factory = sqlite3.Row
        return [dict(row) for row in con.execute(f'SELECT * FROM "{name}"')]
    finally:
        con.close()


def _num(value: str) -> float | None:
    value = (value or "").strip()
    return float(value) if value else None


def read_requests(path: Path) -> list[dict]:
    """Load a requests CSV with numeric fields converted."""
    with open(path, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    for row in rows:
        row["budget_usd"] = float(row["budget_usd"])
        row["secondary_limit_pct"] = float(row["secondary_limit_pct"])
        row["outcome_value_usd"] = _num(row.get("outcome_value_usd", ""))
        row["incentive_cost_usd"] = _num(row.get("incentive_cost_usd", ""))
    return rows


class Dataset:
    """In-memory, indexed copy of the dataset tables and campaign briefs."""

    def __init__(self, dataset_dir: Path = DEFAULT_DATASET):
        self.dir = Path(dataset_dir)
        t = {name: _load_table(self.dir, name) for name in TABLES}

        self.ads = {a["ad_id"]: a for a in t["ads"]}
        self.scope_by_id = {s["scope_id"]: s for s in t["case_scopes"]}
        self.scopes_by_case: dict[str, list[dict]] = defaultdict(list)
        for s in t["case_scopes"]:
            if s["case_id"]:
                self.scopes_by_case[s["case_id"]].append(s)

        self.delivery_by_id = {d["delivery_id"]: d for d in t["delivery_report"]}
        self.deliveries_by_scope: dict[str, list[dict]] = defaultdict(list)
        for d in t["delivery_report"]:
            self.deliveries_by_scope[d["scope_id"]].append(d)

        self.outcomes_by_delivery: dict[str, list[dict]] = defaultdict(list)
        for r in t["outcome_reports"]:
            self.outcomes_by_delivery[r["delivery_id"]].append(r)
        self.secondary_by_delivery: dict[str, list[dict]] = defaultdict(list)
        for r in t["secondary_reports"]:
            self.secondary_by_delivery[r["delivery_id"]].append(r)

        self.limit_by_id = {l["limit_id"]: l for l in t["ad_limits"]}
        self.limits_by_scope: dict[str, list[dict]] = defaultdict(list)
        for l in t["ad_limits"]:
            self.limits_by_scope[l["scope_id"]].append(l)

        self.ab_rows_by_comparison: dict[str, list[dict]] = defaultdict(list)
        self.ab_rows_by_delivery: dict[str, list[dict]] = defaultdict(list)
        for r in t["ab_tests"]:
            self.ab_rows_by_comparison[r["comparison_id"]].append(r)
            self.ab_rows_by_delivery[r["delivery_id"]].append(r)

        self.segments_by_delivery: dict[str, list[dict]] = defaultdict(list)
        for r in t["video_segment_metrics"]:
            self.segments_by_delivery[r["delivery_id"]].append(r)
        for segs in self.segments_by_delivery.values():
            segs.sort(key=lambda r: r["segment_start_ms"])

        # Report and record IDs by prefix, for citation validation.
        self.record_index: dict[str, dict] = {}
        for name, key in [
            ("outcome_reports", "report_id"),
            ("secondary_reports", "report_id"),
            ("ad_limits", "limit_id"),
            ("video_segment_metrics", "segment_report_id"),
            ("delivery_report", "delivery_id"),
            ("case_scopes", "scope_id"),
            ("ads", "ad_id"),
        ]:
            for row in t[name]:
                self.record_index[row[key]] = row
        for cid, rows in self.ab_rows_by_comparison.items():
            self.record_index[cid] = rows[0]

        self.briefs = self._load_briefs()

    def _load_briefs(self) -> dict[str, dict]:
        briefs = {}
        for path in sorted((self.dir / "campaign_briefs").glob("*.md")):
            text = path.read_text(encoding="utf-8")
            m = re.search(r"Campaign ID\*\*\s*`(campaign_\d+)`", text)
            if m:
                briefs[m.group(1)] = {"path": f"campaign_briefs/{path.name}", "text": text}
        return briefs
