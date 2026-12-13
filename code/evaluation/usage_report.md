# Token usage and cost

Run: `marketing_requests.csv`, 500 requests. The code layer makes no model calls; the judgement layer makes at most one call per request and caches each response by a hash of model, prompt version and case packet, so the figures below are the calls whose responses produced this run's `output.csv` (0 of them were made live in this run, the rest were read from the cache).

| Provider | Model | Model calls |
| --- | --- | --- |

| Tokens | Total | Per request |
| --- | --- | --- |
| Input (uncached) | 0 | 0 |
| Cache write | 0 | 0 |
| Cache read | 0 | 0 |
| Output (including thinking) | 0 | 0 |
| **All tokens** | **0** | **0** |

**Estimated cost:** $0.00 in total, $0.0000 per request (Claude Sonnet 4.6 list prices per 1M tokens: input $3.00, output $15.00, cache write $3.75, cache read $0.30; Bedrock regional pricing may differ).

Judgement status by request: not_needed 183, off 317.
