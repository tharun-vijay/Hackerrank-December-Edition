# Campaign planner: code layer plus judgement layer

A planner for the December Orchestrate challenge, in two layers.
- **Code layer** (`planner/`, deterministic). For each marketing request it reads every rule source (request fields, ad-limit notes, question text) into typed constraints and validates them. It then gathers the evidence visible at `as_of`, splits the budget with one generic allocator, and writes the `output.csv` row plus a JSON trace. All arithmetic and rule checks happen here.
- **Judgement layer** (`judge/`, one Claude call per case that needs it). It reads the creatives and writes creative recommendations, proposed A/B designs, creative-condition verdicts and benchmark verdicts. Code validates every item before it is used. The model never sets amounts or numbers: a creative it judges to fail its limit note's condition goes back to the code allocator as a constraint.

## Setup
- Python 3.10 or later. The code layer uses the standard library only.
- The judgement layer needs the pinned Anthropic SDK with Bedrock support (`requirements.txt`, the 1.x line, which Claude Sonnet 4.6 on Bedrock requires):

```bash
uv venv code/.venv && uv pip install --python code/.venv/bin/python -r code/requirements.txt
```

- Model access comes from the environment. AWS credentials come from the standard AWS chain (for example `~/.aws` or `AWS_PROFILE`); nothing is stored in the repository.
  - `JUDGE_MODEL` sets the model; the default is `au.anthropic.claude-sonnet-4-6`, Claude Sonnet 4.6 through an Amazon Bedrock inference profile.
  - `AWS_REGION` sets the region; it defaults to the profile's region.
  - `JUDGE_MODE` is `auto` (call when credentials exist, otherwise use the cache), `cache` (never call) or `off` (code layer only).
- Responses are cached in `code/cache/judgement/`, keyed by model, prompt version and case packet. Without credentials or the SDK, the same command reproduces the submitted `output.csv` from the cache.
- The dataset is read from `../dataset` and opened read-only. Video frames are cut with `ffmpeg` into `code/cache/frames/`.

## Run
From the repository root:

```bash
code/.venv/bin/python code/main.py
```

Writes `output.csv` (500 rows) at the repository root, one trace per case in `code/traces/scored/`, and `code/evaluation/usage_report.md` (model calls, tokens and cost for the run). `--workers N` sets how many cases run in parallel (default 4).

```bash
python3 code/evaluation/main.py
```

Runs both checks:
- `gold` compares the planner with the 37 worked plans and writes `code/evaluation/sample_checklist.md`.
- `scored` checks the output contract, every hard constraint and every model-written item on `output.csv`. It writes `code/evaluation/scored_checks.md` and `code/evaluation/evaluation.md`, which gives one verdict per scored case covering evidence, reasoning and decision.

Use `gold` or `scored` to run one of them.

To run the planner on the samples instead:

```bash
python3 code/main.py --requests dataset/sample_marketing_requests.csv --out /tmp/sample_run.csv --trace-dir /tmp/sample_traces
```

## Layout
| Path | Role |
| --- | --- |
| `planner/data.py` | Read-only loaders and indexes for the SQLite tables, CSVs and briefs |
| `planner/vocab.py` | Sentence splitting, number words, stems, and resolution of metric phrases against the case's own vocabulary |
| `planner/statements.py` | One reader for question sentences, ad-limit notes and measurement definitions; produces typed statements |
| `planner/constraints.py` | Typed constraints, the single "latest effective statement" validity rule, and the validator |
| `planner/audit.py` | Number audits: every number in a question must be explained or consumed; every number in a rationale must come from an answer fact |
| `planner/fallback_reader.py` | Hybrid seam for unexplained sentences: cache read only, no model calls yet |
| `planner/evidence.py` | Evidence at the cutoff: latest visible snapshots, pooled pairs, applicable ad limits, A/B arms, video segments, references |
| `planner/bounds.py` | Interval arithmetic for uncertain rates, headroom and stress tests |
| `planner/policy.py` | Metrics, fundability and options built from the constraints |
| `planner/solver.py` | One allocator over options with caps, all-or-nothing units, cardinality, exclusions and plan-level gates |
| `planner/provenance.py` | Citations derived from the decision's own sources |
| `planner/answers.py` | Answer facts for the rationale: decision counts, planned counts, cushion, stress, spare room, ranking, alternatives, timing, test cost, comparisons |
| `planner/render.py`, `planner/render_util.py` | Output columns, the rationale composer (decision, then one answer per ask), judgement flags and test-budget arithmetic |
| `planner/pipeline.py` | One request end to end, returning the row and the trace |
| `judge/client.py` | Bedrock client (structured outputs, adaptive thinking, cached system prompt) and the response cache |
| `judge/packet.py`, `judge/media.py` | What the model sees: request, asks, answer facts, decision, placements, ads, segments, comparisons, images and video frames |
| `judge/prompt.py`, `judge/schema.py` | System prompt (versioned, part of the cache key) and the JSON schema of the answer |
| `judge/validate.py` | Code checks on every model item: IDs, sources, video windows, copy quotes, test shape, numbers and dates |
| `judge/apply.py` | Creative gates back to the allocator, then recommendations, proposed tests, citations and one rationale sentence into the row |
| `judge/usage.py` | Token and cost report |
| `main.py` | CLI for a full run |
| `evaluation/main.py` | Checklist evaluator: gold comparison; contract, raw-data and per-constraint-type checks; optimality check; validator self-test |
| `POLICIES.md` | Mechanisms, rule map, and mismatch history |

## How comparisons are used
A completed A/B comparison is reported as `analyzed` when all its arm deliveries ran in the case's scopes and were reported by `as_of`. The finding lists each arm's primary result, outcome count, spend and secondary counts against the limit. Today's allocation is decided from the per-placement evidence, not from the test label. When the question asks for a test, the judgement layer proposes one A/B design: two arms, the single element that varies, what stays fixed, and a decision rule on the primary metric and the secondary limit. Code adds the cost of both arms, the money left after rollout, whether the test fits and the result deadline from `test_budget`. A completed comparison that changed more than one thing is reported as analyzed, and the follow-up test isolates one element.

## Determinism, nondeterminism and cost
- The code layer is fully deterministic: ties are broken explicitly and output is sorted.
- Model answers vary between fresh calls. The cache makes a rerun reproduce the submitted output exactly, with no calls. A changed prompt, model or case packet misses the cache and calls again.
- Only cases with a judgement ask, a creative condition, a reference delivery or test pricing are sent to the model. `evaluation/usage_report.md` reports the calls, tokens and estimated cost of the run that produced `output.csv`. On the samples this came to about $0.045 per call.
