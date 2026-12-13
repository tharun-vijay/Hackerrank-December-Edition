"""Token and cost report for one full run (code/evaluation/usage_report.md)."""
from __future__ import annotations

from pathlib import Path

# Anthropic list prices for Claude Sonnet 4.6, USD per 1M tokens; Bedrock regional prices may differ.
PRICES = {"input": 3.00, "output": 15.00, "cache_write": 3.75, "cache_read": 0.30}


def write_report(path: Path, traces: list[dict], n_requests: int, requests_file: str) -> dict:
    recs = [t["judgement"] for t in traces if t.get("judgement", {}).get("usage")]
    models = sorted({r["model"] for r in recs})
    tot = {k: sum(r["usage"].get(k, 0) for r in recs) for k in
           ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")}
    cost = (tot["input_tokens"] * PRICES["input"] + tot["output_tokens"] * PRICES["output"]
            + tot["cache_creation_input_tokens"] * PRICES["cache_write"] + tot["cache_read_input_tokens"] * PRICES["cache_read"]) / 1e6
    total_tokens = sum(tot.values())
    live = sum(1 for t in traces if t.get("judgement", {}).get("status") == "called")
    statuses = {}
    for t in traces:
        s = t.get("judgement", {}).get("status", "not_needed")
        statuses[s] = statuses.get(s, 0) + 1
    n = max(n_requests, 1)
    lines = [
        "# Token usage and cost", "",
        f"Run: `{requests_file}`, {n_requests} requests. The code layer makes no model calls; the judgement layer makes at most one call per request "
        "and caches each response by a hash of model, prompt version and case packet, so the figures below are the calls whose responses "
        f"produced this run's `output.csv` ({live} of them were made live in this run, the rest were read from the cache).", "",
        "| Provider | Model | Model calls |", "| --- | --- | --- |",
    ] + [f"| AWS Bedrock (Anthropic Claude) | `{m}` | {sum(1 for r in recs if r['model'] == m)} |" for m in models] + [
        "", "| Tokens | Total | Per request |", "| --- | --- | --- |",
        f"| Input (uncached) | {tot['input_tokens']:,} | {tot['input_tokens'] / n:,.0f} |",
        f"| Cache write | {tot['cache_creation_input_tokens']:,} | {tot['cache_creation_input_tokens'] / n:,.0f} |",
        f"| Cache read | {tot['cache_read_input_tokens']:,} | {tot['cache_read_input_tokens'] / n:,.0f} |",
        f"| Output (including thinking) | {tot['output_tokens']:,} | {tot['output_tokens'] / n:,.0f} |",
        f"| **All tokens** | **{total_tokens:,}** | **{total_tokens / n:,.0f}** |", "",
        f"**Estimated cost:** ${cost:,.2f} in total, ${cost / n:,.4f} per request "
        f"(Claude Sonnet 4.6 list prices per 1M tokens: input ${PRICES['input']:.2f}, output ${PRICES['output']:.2f}, "
        f"cache write ${PRICES['cache_write']:.2f}, cache read ${PRICES['cache_read']:.2f}; Bedrock regional pricing may differ).", "",
        "Judgement status by request: " + ", ".join(f"{k} {v}" for k, v in sorted(statuses.items())) + ".", "",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    return {"calls": len(recs), "live": live, "cost_usd": round(cost, 2), **tot}
