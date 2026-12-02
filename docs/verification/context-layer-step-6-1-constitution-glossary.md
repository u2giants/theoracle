---
summary: "Step 6.1 proof: Living Company Constitution and auto-discovered glossary (051), tests, deploy, and production counts only."
kind: proof
status: done
read-when: continuing plan_context_layer_and_messy_stream_brain.md Steps 6.2, 7.1, 8.1 or 8.3, or checking how the constitution and glossary reach prompts
---

# Step 6.1 — constitution and glossary: verification

Issue #768, plan `plan_context_layer_and_messy_stream_brain.md` Step 6.1. Counts only; no company text.

## Shipped

- `apps/brain/brain/sql/051_constitution_and_glossary.sql`: `cmap.company_constitution` (token cap 1–1,000 in a CHECK, one active row by partial unique index) and `cmap.business_term`. Seeds no row.
- `apps/brain/brain/constitution.py`: drafts v1 at first read from the current level-2 company report (findings removed, sanitized, trimmed to 1,000 tokens), stored `active=true, updated_by=NULL` and labelled "auto-drafted — review". `save_constitution` writes `version+1` and flips active in one transaction. `framing_block` renders `[COMPANY CONSTITUTION vN]` plus up to 15 matching canonical terms as a sanitized, id-free, non-citable block.
- `apps/brain/brain/glossary.py` + `prompts/glossary_drift.md`: weekly / on-demand job `glossary_drift` on the `intake_gate` seat (fallback `contradictions`); refuses any seat that resolves to the frontier model and never uses `flat`. Writes only `proposed` rows with live evidence; never changes `canonical` or `deprecated` rows.
- Framing is injected into `answer_local.md`, `answer_global.md`, `interview_converse.md` and `recommend.md` through `{{framing}}`.
- Retraction: `retract_or_delete_source_data` already strips `business_term.evidence_source_ids` (Step 1.2 registered it); canonical terms whose only evidence is retracted stop framing. The term cache is keyed on `current_graph_version` + latest `retracted_at`.

## Tests (gate)

`apps/brain/tests/test_constitution.py`: `test_constitution_token_cap_enforced`, `test_constitution_never_creates_fake_citations`, `test_glossary_drift_proposes_without_overwriting_canonical`, `test_migration_seeds_no_row_and_v1_is_drafted_from_company_report`, plus seat, sanitization, scheduling and retraction tests. `tests/test_prompts.py`, `tests/test_schema.py`, `tests/test_answer.py` green.


## Production (2026-12-02 1:34 AM EST)

- Live in brain version `b85fd3a8` (Coolify deployment `dd5l6651dccecbpbc6cqwmie`, released by the Step 1.3 session, undrained 1:35 AM EST).
- `cmap.company_constitution` and `cmap.business_term` exist; both hold 0 rows, as the migration intends.
- The first summary draft has not been written yet. The current map version (62) has no company-wide report: the newest is in version 59, and a `communities` rebuild is running. The draft is written on the first read after that rebuild.
- The first weekly `glossary_drift` job was queued automatically at 1:34 AM EST.

## For Steps 6.2, 7.1, 8.1, 8.3

- Read the constitution with `constitution.active_constitution(conn)` (caller commits; may draft v1). Admin writes go through `save_constitution` (raises `ValueError` over 1,000 tokens).
- Glossary rows: promote by setting `status='canonical'` and `updated_by`; call `constitution.clear_cache()` after any write.
- `framing_block(text)` never raises and returns `""` before 051 exists; reuse it rather than building another framing path.
