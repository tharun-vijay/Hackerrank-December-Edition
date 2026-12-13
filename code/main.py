"""Campaign planner: code layer plus the judgement model layer.

The model layer is configured by environment (JUDGE_MODE, JUDGE_MODEL, AWS_REGION; see
code/judge/client.py). Without credentials it reads cached responses only.

Usage:
    code/.venv/bin/python code/main.py         # scored requests -> output.csv
    python3 code/main.py --requests dataset/sample_marketing_requests.csv \
        --out code/evaluation/sample_run.csv --trace-dir code/traces/samples
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from planner.data import DEFAULT_DATASET, REPO_ROOT, Dataset, read_requests  # noqa: E402
from planner.pipeline import plan_request  # noqa: E402
from planner.render import COLUMNS  # noqa: E402


def write_csv(rows: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    ap.add_argument("--requests", type=Path, default=DEFAULT_DATASET / "marketing_requests.csv")
    ap.add_argument("--out", type=Path, default=REPO_ROOT / "output.csv")
    ap.add_argument("--trace-dir", type=Path, default=REPO_ROOT / "code" / "traces" / "scored")
    ap.add_argument("--no-traces", action="store_true")
    ap.add_argument("--workers", type=int, default=4, help="parallel requests (model calls dominate the run time)")
    args = ap.parse_args(argv)

    ds = Dataset(args.dataset)
    requests = read_requests(args.requests)
    rows = []
    if not args.no_traces:
        args.trace_dir.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        results = list(pool.map(lambda r: plan_request(ds, r), requests))
    traces = []
    for req, (row, trace) in zip(requests, results):
        rows.append(row)
        traces.append(trace)
        if not args.no_traces:
            (args.trace_dir / f"{req['case_id']}.json").write_text(
                json.dumps(trace, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    write_csv(rows, args.out)
    funded = sum(1 for r in rows if r["allocations_json"] != "[]")
    status = {}
    for t in traces:
        s = t["judgement"]["status"]
        status[s] = status.get(s, 0) + 1
    print(f"wrote {len(rows)} plans to {args.out} ({funded} with allocations)"
          + ("" if args.no_traces else f"; traces in {args.trace_dir}")
          + "; judgement: " + ", ".join(f"{k} {v}" for k, v in sorted(status.items())))
    if args.requests.resolve() == (DEFAULT_DATASET / "marketing_requests.csv").resolve():
        from judge.usage import write_report
        rep = write_report(Path(__file__).resolve().parent / "evaluation" / "usage_report.md", traces, len(requests), args.requests.name)
        print(f"usage: {rep['calls']} model responses ({rep['live']} live), estimated ${rep['cost_usd']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
