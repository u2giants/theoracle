---
summary: "Steps 1.1 and 1.2 proof: migration 046 live, continuous intake_collect deployed and enabled, Phase 1 24-hour clean window started (counts only)."
kind: proof
status: done
read-when: continuing plan_context_layer_and_messy_stream_brain.md Steps 1.3 or 2.3, or checking the Phase 1 clean window
---
# Steps 1.1 and 1.2 — connectors, retraction and continuous collection: verification

Issue #768, plan `plan_context_layer_and_messy_stream_brain.md` Steps 1.1 and 1.2. Counts and ids of build artifacts only; no staff names, emails or source text.

## Shipped
- Step 1.1: PR #785, merge `05bb413469cf4d9b7b90ffd3ed24a75c01d22e42`, Brain CI run `46800861797` (green), brain image run `46802762544` (green).
- Step 1.2: PR #794, merge `d6aa6560fc3ac05b7821d9246625f8236b00fd83`, Brain CI run `46806198765` (green), brain image run `46813444431` (green).
- Coolify `oracle-brain` deployment `q23slwbxqmveemsgsd0y0cl3` (`BRAIN_IMAGE_TAG` = 1.2 merge, carries 046), released through drain, 2026-12-01 11:57 PM EST. Deployment `sejvi7rlue1mgb4ryjktw8lq` turned collection on, 11:58 PM EST.

## Tests (gates)
- 1.1: `tests/test_schema.py` green (including `test_migrate_runs_twice_without_error`, `test_all_tables_exist`, new 046 seed/retraction and no-email-literal tests).
- 1.2: `tests/test_intake_collect.py` all named tests plus `tests/test_worker.py::test_retry_backoff_never_exceeds_1800_seconds`. Full local brain suite: 903 passed; CI green.

## Production, read-only, 2026-12-01 11:59 PM EST
- `cmap.connector_state` and `cmap.intake_roster` exist; connector_state seeded 3 rows (clickup, teams_chat, email), all `healthy`.
- Retraction columns present: 3 of 3 (`source.retracted_at`, `intake_item.retracted_at`, `intake_item.suppress_recollect`).
- `/health`: `ok`, `db`, `graph` all true; drain lifted.
- Roster seeded at runtime from the private Coolify setting with the plan's default 4 PM/Licensing staff (open business question 1): 4 rows. Public SQL holds 0 staff emails.
- `intake_collect` queued: 1 `delta` + 4 `backfill` (one per roster member).

## Phase 1 clean window
Started 2026-12-01 11:59 PM EST, when collection was enabled. Delta partitions report `awaiting_backfill` until each member's 90-day backfill finishes; the window is judged at 2026-12-02 11:59 PM EST against zero silent stalls and zero lost per-partition watermarks.

## Phase 1 live proof, 2026-12-24 12:40 PM EST
Both halves of the Phase 1 gate are met. Counts only.

- **24-hour collection:** 45 delta runs in 24 hours, 0 failed, 0 stuck; 119 of 119 partitions hold a watermark, 0 lagging, 0 silent stalls. First clean window: [December 10](https://github.com/u2giants/theoracle/issues/768#issuecomment-7601849951).
- **Item withdrawal before a rebuild:** all 21 sources withdrawn after graph version 705 was projected (48 chunks, 33 relations): 0 chunks searchable, 0 relations live.
- **Item withdrawal after a rebuild:** a sample of 80 sources withdrawn in the five hours before graph version 705 (131 chunks, 60 relations): 0 chunks searchable, 0 relations live.
- **Answer records:** 0 of 65 traces from the last 14 days cite a withdrawn source.
- **Admin delete:** four sources removed through `DELETE /sources/{id}` on [December 10](https://github.com/u2giants/theoracle/issues/768#issuecomment-7595962182), 0 left at once; after the graph and report rebuild (version 106) [0 references remained](https://github.com/u2giants/theoracle/issues/768#issuecomment-7603667301).
