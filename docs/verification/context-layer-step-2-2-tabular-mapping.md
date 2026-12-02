---
summary: "Step 2.2 proof: configurable CSV/XLSX structured mapping (047), Cypher sanitizer and the J1 metric hook — tests, deploy and live schema check."
kind: proof
status: done
read-when: continuing plan_context_layer_and_messy_stream_brain.md Step 2.3, or adding a CSV/XLSX mapping
---

# Step 2.2 — CSV/XLSX mapping and Cypher sanitizer: verification

Issue #768, plan `plan_context_layer_and_messy_stream_brain.md` Step 2.2. Synthetic fixtures only.

## Shipped

- PR #791, merge commit `a9e4c9dbc599982a8b5b932d102b1228bc1d031b`, Brain CI run `46804122773`, brain image run `46804139706` (green).
- Coolify `oracle-brain` deployment `4gl8g7zybqsvdspkdbtf2xx7` finished with `BRAIN_IMAGE_TAG` = merge commit.

## `047` split

`047_structured_mappings.sql` holds only `cmap.structured_mapping`. Step 2.3 appends its idempotent event-log DDL to the same file, as the plan directs.

## Tests (gate)

`tests/test_schema.py`, `tests/test_structured_mapping.py::test_csv_mapping_creates_entities_and_rejects_bad_rows`, `::test_bad_csv_rows_rejected_cleanly`, `::test_metric_hook_runs_only_when_metric_def_exists`, `tests/test_project.py::test_cypher_control_chars_and_injection_sanitized`, `tests/test_api_auth.py` (all three `/structured-mappings` routes admin-only). Full local brain suite: 899 passed.

Synthetic fixture result: 2 good rows → PRODUCES 2, OWNS 1 (0 model calls, every quote an exact row line); 2 bad rows (empty key, unknown type) recorded in `read_notes.structured_mapping.errors`; the source did not fail.

## Live proof (2026-12-01 10:41 PM EST)

Read-only production check after deploy: `to_regclass('cmap.structured_mapping')` is present (migration applied at brain start-up), 0 mappings configured, worker jobs completing. No production mapping is configured yet, so no production relations come from this step until an admin adds one through `POST /structured-mappings`; structural relations added in production by this step: **0** (by design — the fixture proves the mapper).
