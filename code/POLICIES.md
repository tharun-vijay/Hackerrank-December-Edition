# Code-layer policies

The code layer does every calculation and hard rule check. Rules are not written per phrasing. Every source of rules is read into typed constraints:
- the request fields;
- the ad-limit notes;
- the question text.

A few generic mechanisms then enforce them. The model layer (not built yet) will only add judgement. For rule reading the design is **hybrid**: the code reader goes first, and a model may later read only the sentences the number audit cannot explain, writing into the same schema.

## Mechanisms

| Mechanism | Module | What it does |
| --- | --- | --- |
| Statement reader | `planner/statements.py` | One reader for question sentences, ad-limit notes and measurement definitions. It finds entities (ad/delivery IDs, $ amounts, %, counts, dates, region names, metric phrases) and operator cues: at least / at or below / at most / zero, just / only N, covers … together, effective on … was/is, per arm / one-time fee, contribution per …, project … rounding down, adjudicated / unresolved, fixed options, overlaps. Each combination becomes a typed statement. |
| Typed constraints | `planner/constraints.py` | `cap` over any member set (scope cap, ad limit and named cap are the same type), `booking_unit` (all-or-nothing), `cardinality`, `evidence_threshold`, `metric_gate` (request limit and extra gates, leg- or plan-level), `value_term`, `projection`, `test_term`, `supplement` (cohort counts), `option` (question-supplied bookings), `reference`, `test_condition`. |
| One validity rule | `constraints.latest_effective` | For ad limits, named caps and contribution terms alike: per subject, the latest statement reported and effective by `as_of` wins. A note whose wording says "provisional" or "next" while its dates make it current is flagged. |
| Vocabulary resolution | `planner/vocab.py` | A metric phrase in the text is matched by word stems against the metrics reported on that case's own deliveries. An ambiguous phrase is reported, never guessed. |
| Interval arithmetic | `planner/bounds.py` | A rate with unresolved units is [observed/den, (observed + unresolved × max per unit)/den]. The gate is met if the worst side meets it, failed if the best side fails it, and otherwise undetermined. The same module provides headroom and stress-test rates. |
| One allocator | `planner/solver.py` | Bookable options are historical pairs (divisible), all-or-nothing limits, and question-supplied fixed options. All caps, cardinalities, exclusions, plan-level gates and the budget apply to every option. Cost-per-outcome clients use priority fill in efficiency order. Count and net-value clients get the discrete set that maximises the expected objective. |
| Provenance citations | `planner/provenance.py` | Every output claim cites its sources: reported metric rows, funded deliveries, the binding cap, and the strongest pair behind each distinct exclusion reason. |
| Number audit | `planner/audit.py` | Every number in a question must equal a request field or case record, appear in the case's creative or brief text, be part of an alphanumeric token, or be consumed by a statement. Sentences with leftover numbers go to the fallback reader and are flagged `needs_model_reading`. |
| Validator and fallback seam | `constraints.validate`, `planner/fallback_reader.py` | Every constraint, from any reader, must take its numbers verbatim from its source text, use IDs that exist and belong to the case, name metrics in the case vocabulary, and carry ISO dates. Invalid constraints are dropped and flagged. The fallback reader serves cached answers keyed by sentence hash; it makes no model calls yet. |

## Rule map (R-numbers kept for continuity)

| Rule | Mechanism | Basis | Status |
| --- | --- | --- | --- |
| R1 Cutoff | Latest snapshot visible by `as_of` per delivery and event/metric; null count means pending. The validity rule covers dated statements. | case_01, case_02, case_26 | Gold-verified |
| R2 Scope | Only eligible case scopes and campaign ads are bookable. Metric rows cover every delivered pair in an eligible scope. | case_02 | Gold-verified |
| R3 Primary metric | By objective: cost per outcome, outcome count, or outcomes × value − spend | case_03, case_12, case_27 | Gold-verified |
| R4 Secondary metric | Rate and the request gate. Pending gives null unless a supplement bounds it (R13). | all samples | Gold-verified |
| R5 Fundable | Settled primary with outcomes > 0, and the secondary gate met | all samples | Gold-verified |
| R6 Rank | Objective per dollar. Ties go to outcomes, then ad_id, then scope_id. | all samples | Gold-verified |
| R7 Caps | `cap` constraints over any member set. A $0 cap removes the pair. | case_01, case_26, case_35 | Gold-verified |
| R8 Priority fill | The solver's priority goal | case_16, case_26 | Gold-verified |
| R9 Evidence threshold | `evidence_threshold` from "at least N … outcomes" | 40 scored requests | Scored-only |
| R10 Named caps | `cap` with an ads-only member set and dated amounts | case_82 | Scored-only |
| R11 Value terms | Most specific `value_term` (ad+scope > ad > all), then latest effective. The request incentive is deducted unless the term is stated after incentive. | case_12, case_27 (request value); case_36, case_59 | Gold-verified (request path); scored-only otherwise |
| R12 All-or-nothing and cardinality | `booking_unit` from "indivisible / no partial / full $N booking" notes. `cardinality` from "at most / just / only N" and "alternatives". | case_63, case_59 and 18 more | Scored-only |
| R13 Bounds | A `supplement` attaches to the pending report whose denominator equals the stated cohort; the interval decides the gate. | case_642, case_643 | Scored-only |
| R14 Extra gates | `metric_gate` with a resolved metric: leg-level (for example "require zero …", "N% cap in every funded market") or plan-level ("combined … counts") | case_382, case_429, case_442 | Scored-only |
| R16 Creative gates | A `creative_gate` comes from a model verdict that the creative clearly fails the condition in its limit note. The quoted condition must appear in the note. The pair is excluded and the allocator runs again. "Unclear" changes nothing. | judgement layer | Scored-only |
| R15 Projections and supplied options | `projection` rounding for fixed amounts, and `option` constraints for question-supplied bookings with projected counts, overlaps and plan-level gates | case_470 and 9 more; case_293, case_442 | Scored-only |

## Answering what the question asks

Each question or imperative sentence in a request is read as an **ask** (`statements.read_asks`), with one or more types from cue words. `answers.answer_facts` computes the facts for every request, each with its numbers, dates and source records. `render.compose_rationale` then writes the rationale in this order: the decision first, then one answer per code-type ask in question order, then the unallocated amount and the most decisive context, within about 70 words.

| Ask type | Answered by | Fact the code computes |
| --- | --- | --- |
| allocation, value | code | funded placements with amount, client metric, outcome count and the counts behind the secondary rate; supplied options with planned counts; projections for every fixed-price booking |
| planned_counts | code | expected outcomes at historical rates (with projection rounding); combined outcomes and secondary counts of the funded placements; supplied-option totals |
| cushion, bounds | code | points of room and events of headroom (`bounds.headroom`); best and worst case from supplied cohorts, funded or not |
| stress | code | the rate after one more adverse event (`bounds.stressed_rate`); dollars at stake per reversed outcome for net value |
| spare_room | code | the binding cap each placement fills, room left, scopes with a $0 cap, the money left unallocated |
| order | code | the ranking of every placement that passes the checks |
| blockers | code | the strongest excluded placement per reason, compared with the funded one, and losing supplied options |
| timing | code | pending reports with their dates against the decision deadline; the amount that can be committed today |
| test_feasibility | code | test cost against the money left after rollout, and the result date |
| comparison_result | code | completed comparison arms with outcomes, spend and secondary counts |
| creative, test_design, benchmark, definition | model (later) | flagged `model_ask` in `needs_judgement`; video-segment CTA rates are computed as supporting facts |

**Hybrid seam for prose.** The trace stores `asks`, `answer_facts` and `rationale_audit`. A later model rewrite may only use numbers and dates found in the facts. It must keep every code-type ask answered and must not name a funded placement as held back. Otherwise the code rationale stands.

## Judgement layer (`judge/`)
The model adds judgement only. It sees a packet built from the code layer's results (request, asks, answer facts, decision, placements, ad copy, video segment metrics, comparisons, references, test budget) plus the client and peer creatives: images, and video frames at the opening and at each reported segment start. It returns structured JSON. Code checks every item and drops any that fails, with the reason kept in the trace:

| Item | Checks before use | Where it goes |
| --- | --- | --- |
| Creative recommendation | Only when an ask needs creative or test judgement. Client ad of the campaign. Source in the case. A video window inside the ad's reported segments (code formats it as mm:ss). A copy quote found in the named ad's copy. Numbers and dates in the prose found in the packet. | `creative_recommendations_json`, with the source added to `evidence_refs_json` |
| Proposed test | Only for a test-design ask. Two arms, something varied (exactly one element when the question asks for a single edit), held-fixed items, a decision rule that names the secondary limit's value. | `comparisons_json` as `proposed`; code adds cost, money available, fit and result deadline |
| Creative-condition verdict | Only for a limit note with a creative condition on that placement. The quoted condition must appear in the note. | "fails" becomes an R16 `creative_gate`; "meets" and "unclear" are cited |
| Reference verdict | A reference delivery of this case | Its citation note |
| Rationale addition | One sentence. Every number and date must come from an answer fact. The rationale stays within 95 words. | Appended to the code rationale (not after a gate changes the plan) |

## Mismatch and issue history
- 2026-12-13, judgement layer, samples with Claude Sonnet 4.6 on Bedrock, prompt judge-v5. The 10 sample cases that need judgement were called; allocations, unallocated budget and metrics stay at 37/37. 5–7 of 7 gold creative recommendations match on ad and element (it varies between fresh calls), both gold video timestamps overlap, and 7/7 gold proposed tests match on the varied element.
  - Fixes on the way:
    - code now formats video windows from seconds, because the model wrote "0:00–3:00" for 0–3 s;
    - asks are referenced by number, not by quoted text;
    - the decision-rule limit is matched by value, so "10.0%" counts;
    - creative items are accepted only when the question asks for them;
    - the rationale gets one checked sentence instead of a full rewrite, which was rejected 9 times out of 10 for dropping numbers;
    - the ask reader now covers "Write / Draft / Find / Sketch …" and is case-insensitive, so case_30, case_636 and case_637 reach the model.
  - Three sample cases fail rationale checks with the code layer alone: case_24 and case_637 (ask marker) and case_26 (106 words). The scored set passes.

- **2026-12-13, prototype vs gold:** a naive rule matched 34/37 allocations.
  - case_16 and case_26 needed fill-after-cap (R8).
  - case_35 needed skip-$0-cap (R7).
  - 25 metric rows in case_03, case_12 and case_27 needed the objective-specific primary metric (R3).
- **2026-12-13, first full build:** 37/37 on all three checks. Citation recall was 712/752, then 718/752 with a same-region heuristic.
- **2026-12-13, scored set:** contract and constraints passed 500/500, but four question families needed rules (worst-case cohorts, a second zero check, at most one block, reservation projections). The evaluator then flagged case_642, which was funded on a pending report; its check was taught the bound.
- **2026-12-13, generic refactor:** the phrase-specific handlers were replaced by the mechanisms above, including the hard-coded `live_mode_misrouting_rate`, a cohort regex, a product-name list and separate allocator branches.
  - Gold is still 37/37 on all three checks. Citation recall rose to 726/752 with provenance citations and no region heuristic.
  - Scored checks: 500/500, 0 unexplained numbers, 0 dropped constraints, validator self-test passing, optimality check passing.
  - Two allocations changed, both from mishandled question-supplied fixed options:
    - case_293 now books the two standalone options ($60 + $60, 20 orders, combined uninstalls 4/40 = 10% ≤ 10%) instead of a history-based $62/$58 split.
    - case_442 books the $42 + $58 bundle and leaves $20, because the Seattle standalone's 3/20 = 15% breaks the 12% per-market cap.
- **2026-12-13, answering the question's asks:** case_293 and case_442 ask for planned counts that the rationale did not state. This was a general gap: 472 of 500 scored requests contain an ask.
  - Added the ask reader, answer facts and the fact-based rationale composer.
  - Gold rationale fact recall rose from 34/122 to 99/122 (same counting), with median length 69 words on the samples and 48 on the scored set.
  - Scored: every code-type ask answered, 0 numbers or dates without a supporting fact, 0 contradictions; 416 asks that need the model are flagged.
  - Fixed: scopes that share a region are now named apart (for example, "the ineligible Midwest scope"); the reason for holding the budget now follows the actual exclusions (case_470 holds because no booking returns positive net value, not because of the secondary limit).
  - Found and fixed a regression from the generic refactor: excluded fixed-price bookings had lost their projections in `decision_metrics_json`. In case_470 the two $135 reservations again project 19 and 14 orders (-$35.25 and -$44 net).
  - Allocations and unallocated amounts are unchanged for all 500 cases.
