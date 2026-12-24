---
summary: "Step 2.3 proof: object-centric event log, object links, OCEL 2.0 export and coverage ledger (#768). Counts only."
kind: proof
status: done
read-when: "working on process events, OCEL export or the coverage ledger"
---

# Context layer Step 2.3: object-centric event log, object links, OCEL 2.0, coverage ledger

Issue #768, plan `plan_context_layer_and_messy_stream_brain.md` Step 2.3. Written 2026-12-02 1:50 AM EST.
Aggregate counts only; no records, names, SKUs or customer/vendor identifiers.

## Code
- [PR #814](https://github.com/u2giants/theoracle/pull/814), merge `b00a1c6d`, Brain CI run `46820190082` success.
- Also fixes the real items in review findings #789 and #793.
- Full local brain suite: 929 passed. Named tests in `apps/brain/tests/test_process_events.py`:
  `test_clickup_status_transition_emits_bounded_ocel_event_and_coverage`, `test_csv_milestone_links_order_sku_sample`,
  `test_event_requires_matching_chunk_source_pair_and_updates_on_correction`, `test_ocel_journey_roundtrip_and_retraction`; plus `tests/test_schema.py`.
- Fixture result (synthetic export): 9 events, object links incl. 2 shipments fulfilling one order line;
  two revisions of one SKU kept apart; ambiguous sample returned `unknown`; retraction removes only the retracted export's links.

## Live (read-only checks, 2026-12-02 1:25–1:42 AM EST)
- Production Brain image `e1c8f4bc` contains `b00a1c6d` (verified with `git merge-base --is-ancestor`); worker undrained.
- Migration `047` applied: all five `cmap.process_*` tables exist in production.
- Production rows: `process_event` 0, `process_event_object` 0, `process_object_link` 0, `process_coverage` 0.
- Why zero: the one-time `structured_backfill` job that writes events for existing ClickUp tasks is queued
  (since 1:03 AM EST). The single main-lane worker ran a `meeting_sweep` until 1:31 AM EST, then a `communities` rebuild
  (from 1:39 AM EST); 348 jobs were queued at 1:42 AM EST.

## Coverage ledger (production, today)
| object_type × function slice | complete cases | Phase 9 gate (≥30 and ≥14 days or full export) |
|---|---|---|
| every slice | 0 | not met |

Inputs present: 46 current, map-eligible ClickUp task threads (event-capable once the backfill runs; at most a
`partial_snapshot` case each until repeated polls exist). Inputs absent: 0 CSV/XLSX sources, 0 structured mappings,
no order, order-line, shipment or SKU export.

## Product journey across two departments plus an outside party
Not reconstructable today. Missing evidence: an authorized order-line / fulfillment export with explicit order,
line, SKU (with revision), shipment and customer/vendor identifiers, plus a structured mapping (`event_col_map`)
for it. ClickUp headers carry no order, SKU or shipment field, so they cannot link a task to a product.

## Update 2026-12-02 4:55 AM EST — backfill ran
The one-time `structured_backfill` ran at 2:08 AM EST (state done, 1 attempt, no error). Production now:
`process_event` 50 (all ClickUp, from 33 task threads), `process_coverage` 33 cases (object type `task`, all with a
function, all `partial_snapshot`, spanning about 675 days), `process_object_link` 0. Complete cases per slice: 0.
Phase 9 gate: not met. A single snapshot is not a complete case; repeated polls or a full export are needed.
Product journey: still not reconstructable, for the missing evidence listed above.
