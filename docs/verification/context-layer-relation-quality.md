---
summary: Step 3.4 measures relation quality, audits catch-all relations and records the offline party comparison.
kind: proof
status: done
read-when: checking the relation mix, catch-all audit or offline Splink results
---

# #768 Step 3.4 — relation quality, catch-all audit and offline Splink

Measured 2026-12-02 3:05 AM EST on production, read-only, through the session
pooler. Counts only; the audit sample, labels and the Splink report are kept
in a private notes folder off GitHub.

## Relation mix (`count_relations()`, the same numbers `/relations/quality` serves)

Since #2293 the job `relation_quality` counts this once a week (night to Sunday), or when an
administrator asks, in reads of at most 30 seconds. The page and each eval run
only show the stored result and its time; neither counts.

Active relations only: `status='current'`, not expired (`valid_to`) and not
retracted (`retracted_at`, Step 3.3).

| | Baseline 2026-12-01 (before 2.1/2.3/3.1) | Now 2026-12-02 |
|---|---|---|
| Relations counted | 83,266 | 71,929 |
| `APPLIES_TO` (catch-all) | 75,788 (91.0%) | 64,850 (**90.2%**) |
| `HANDS_OFF_TO` / `PERFORMS` / `PRECEDES` / `PART_OF` / `DEPENDS_ON` | 1,570 / 1,121 / 820 / 744 / 532 | 1,424 / 1,130 / 774 / 744 / 481 |
| Who does what (Person/Role ↔ Process/Step/Decision) | 3,199 | 2,819 |
| Step ↔ Step/Process | 1,275 | 973 |
| Person / Role / Process / Step with any relation | 394 / 215 / 2,103 / 6,510 | 359 / 193 / 1,825 / 5,472 |
| Person→Role links (`person_role_map`, Step 3.1, not relations) | — | 54 |

The catch-all share is lower than the 91% baseline (90.2%), but only a little.
Most of the drop in totals comes from Step 3.3 excluding retracted-source
relations, not from new structural edges. Step 2.1 added 138 structural
relations; Step 3.1 adds person→role links outside the relation table; Step
2.3's event-to-object links are pending (production event log still has 0
rows, backfill queued).

## Audit of 200 random current `APPLIES_TO` rows

Sample: 200 rows ordered by a fixed hash of the row ID. Each row judged only
from its own stored `quote`.

| Outcome | Rows |
|---|---|
| A specific existing type is literally supported by the quote | **7 (3.5%)** — `OWNS` 2, `DEPENDS_ON` 2, `USES` 1, `BLOCKED_BY` 1, `PRECEDES` 1 |
| `APPLIES_TO` is the right type (a rule applying to a role, step or product) | 13 (6.5%) |
| No real structural relation in the quote (status lines, requests, chat remarks) | 180 (90%) |

**Decision (plan rule: build only if ≥ 25%):** 3.5% < 25%, so the
`relation_retype` job is **not built**. No `previous_rel_type` column, no
`BRAIN_RELATION_RETYPE_ENABLED` flag, and the two retype tests do not apply.
Re-typing cannot fix the catch-all: 90% of these rows are not process
relationships at all. Structural edges must come from deterministic mapping
(Steps 2.1, 2.3) and role lifting (3.1).

## Offline Splink comparison (vendors and customers)

Code: `apps/brain/eval/process_tools/splink_compare/` (separate locked
environment, `requirements.lock`; never imported by `brain/`).

| Measure | Count |
|---|---|
| Vendor + Customer entities compared | 709 |
| Pairs flagged by the original alias check (included name-only matches) | 57 |
| Records with an independent field (domain or address) | **0** |
| Deterministic multi-field matches | 0 |
| Splink candidate pairs | 0 |

Result: **exploratory, no candidates.** The rule forbids matching on name
alone, and no vendor or customer entity carries a domain, address or trusted
ID yet, so there is nothing Splink may compare. The corrected alias count has not been measured. Splink prediction did not run. No precision/recall can be
reported because there are no eligible pairs or labels. Nothing was merged;
the report is proposal-only and expires on retraction or graph-version change.

### Rerun on real companies, 2026-12-24

`cmap.party` now holds companies with email domains, so the comparison could run
for the first time. Internal records and free-mail domains were left out. The
first run failed because an all-empty address column was read as a number;
`run_splink.py` now keeps every column as text.

| Measure | Count |
|---|---|
| Distinct company + domain records compared | 1,085 |
| Same type, same domain pairs (eligible) | 503 |
| Settled by the deterministic name + domain rule | 52 |
| Splink candidates at the 0.9 threshold | **0** |
| Other pairs at Splink's highest score (0.779) | 37 |
| Of those 37, judged the same company by the AI reader | 22 |
| Of those 37, a different or combined company | 15 |
| Same name, different domain (refused, never matched on name alone) | 217 |

Rejected false matches include a national retailer paired with its Canadian
company, and two separate legal entities of one buying office, all at the top
score. Nine of the deterministic pairs scored lower than those false matches.

**Decision:** Splink is not adopted. It adds nothing at 0.9, and lowering the
bar to 0.779 would merge about 4 wrong pairs in 10. The deterministic rule
stays. The labels come from one AI reader, not staff. Nothing was merged; the
pair list stays private.

## Tests

`tests/test_relation_quality.py::test_relation_mix_counts_catch_all_and_who_does_what`,
`::test_relation_mix_is_per_function`, `::test_page_uses_the_stored_result`,
`tests/test_splink_offline.py::test_splink_candidate_isolation_and_expiry`,
`tests/test_api_auth.py` (`GET /relations/quality` is admin-only).

Each eval run stores the newest count, marked `older_than_map` when the map
was rebuilt since, as `relation_quality` inside `cmap.eval_run.models`
(`results` is the per-question list, so a key there would break its shape).
Reported only, never a gate.
