---
summary: "Step 2.1 proof: zero-LLM ClickUp-header and directory mapping, tests, deploy, and structural relations added in production (counts only)."
kind: proof
status: done
read-when: continuing plan_context_layer_and_messy_stream_brain.md Steps 2.2, 2.3 or 3.4, or checking what deterministic mapping added
---

# Step 2.1 — deterministic structured mapping: verification

Issue #768, plan `plan_context_layer_and_messy_stream_brain.md` Step 2.1. Counts only; no source text.

## Shipped

- PR #788, merge commit `658fe0b087c0177f134cc03d7556c81a8db7f257`, Brain CI run `46801823205` (green), brain image run `46802237810` (green).
- Coolify `oracle-brain` deployment `jwbjp65p81g3xt6dzkcd6flt` finished with `BRAIN_IMAGE_TAG` = merge commit, 2026-12-01 10:25 PM EST.

## Tests (gate)

`apps/brain/tests/test_structured_mapping.py`: `test_clickup_header_extracted_without_llm` (0 model calls, every quote is an exact chunk line, idempotent re-run), `test_directory_sync_seeds_person_role_entities`, plus residual-text routing, relations re-run preservation and backfill tests. Full local brain suite: 889 passed.

## Structural relations added (gap 12)

Fixture (synthetic task, two assignees, two dependencies): PERFORMS 2, PART_OF 1, DEPENDS_ON 2, USES 1.

Production, measured read-only 2026-12-01 10:26 PM EST after the `structured_backfill` job finished:

| rel_type | added |
|---|---|
| PART_OF | 60 |
| PERFORMS | 78 |
| DEPENDS_ON | 0 |
| USES | 60 |

60 of 60 ClickUp header chunks mapped (0 without a parseable header). Gap-12 structural set added: **138**. DEPENDS_ON is 0 because no collected production ClickUp task carries dependencies today; the mapping is proven on the fixture. HANDS_OFF_TO / PRECEDES are not derivable from ClickUp headers. Directory aliases with `source='directory'`: 58 (directory sync seeds Person / Role / Department entities on its next 15-minute pass).
