---
summary: "Step 4.1 proof: decision, approval and exception precedent ledger (049), point-in-time snapshots, extractor, tests, deploy and production state (counts only)."
kind: proof
status: done
read-when: continuing plan_context_layer_and_messy_stream_brain.md Steps 4.2, 8.1 or 8.3, or checking what the decision ledger stores
---

# Step 4.1 — decision precedent ledger: verification

Issue #768, plan `plan_context_layer_and_messy_stream_brain.md` Step 4.1. Counts only; no names or source text.

## Shipped

- Migration `apps/brain/brain/sql/049_decision_precedents.sql`: `cmap.decision_record` exactly as the plan lists, composite `(chunk_id, source_id)` foreign key (adds `chunk_id_source_unique` if Step 2.3's `047` has not yet), the three named indexes, `decision` added to `cmap.extraction` stages, and `cmap.accountable_role_v` re-created to also count active deciders' roles.
- One extra column, `prompt_hash` (default `''`), is the extractor's idempotency key per `(chunk_id, prompt_hash)`. No `policy_ref`, `supersedes_decision_id` or `relies_on_decision_ids` (plan §7).
- Extractor `apps/brain/brain/extract/decisions.py`, prompt `apps/brain/brain/prompts/decision_extract.md`, worker job `decisions`.
- `intake_gate.md` now names cross-SKU / policy exceptions, management overrides and precedent-setting approvals as `knowledge`.

## How it runs

- A `decisions` job is queued for each source right after its relations finish (both the single and the batched path). Chain heal (`ensure_chain`) re-queues sources whose relations finished in the last 7 days and were missed. The older corpus is **not** backfilled in bulk: a `decisions` job with `{"function_id": ..., "limit": N}` extracts one function, which is the Step 4.2 single-function pilot.
- Seat: `relations_messages` for message sources (non-frontier, #607 L9), `relations` for documents and meetings.
- Candidate chunks: map-eligible, not retracted, `passage_kind` in `process` / `responsibility` / `rule`, or text naming a decision, approval, exception, override, waiver or sign-off.
- Every record's quote must be found by `find_quote()` in the persisted chunk; drops are counted in `cmap.source.read_notes['decisions']['drop_reasons']`.
- No decider is stored for routine approvals, portal templates, or system authors (the `ClickUp` header speaker and similar).
- `decided_at` is the time of the message that first said the quote, looked up in the stored conversation (#2764): a passage stores only its first message's time, and a reply repeats older mail. Words that message may itself be quoting keep only its day, or the earlier day written at the start of their line ("10.24.25 Name: ..." or "10.24.25 Name - LIC Status: ...", month first; a sentence that names a date is not such a note): mails carry logs of dated notes along for months. A `decisions` job with `{"redate": true}` corrects saved records without a model; the old date stays in `context_snapshot.redated_from`.
- `context_snapshot` is built in Python/SQL with zero model tokens: thread turns sent at or before `decided_at`, `process_event` rows that occurred at or before it (when `047`'s table exists), and the `ideal_policy` source for the same function dated at or before it and not superseded by then. Missing fields are `"unknown_at_decision_time"`. `snapshot_timing` is `at_decision_time` only with a turn timestamp plus some contemporaneous evidence; otherwise `post_hoc_backfill`.
- Commit-time forgetting (`retract_or_delete_source_data`) sets `retracted_at` and clears the vector; a hard delete cascades the row away.
- An embedding failure keeps the quoted record without a vector (listed, never vector-retrieved); a failed model call leaves that chunk to the next run.

## Tests (gate)

`apps/brain/tests/test_decisions.py`: `test_exception_precedent_extracted_with_verbatim_quote`, `test_snapshot_excludes_post_decision_state_and_marks_unknown`, `test_composite_chunk_source_fk_and_retraction_enforced`, `test_unquoted_decision_dropped`, `test_prompt_injection_quote_rejected`, `test_message_source_uses_non_frontier_seat`, `test_routine_approval_sender_and_system_authors_are_not_deciders`; plus `tests/test_prompts.py` and `tests/test_schema.py`. The older OpenRouter Decisions-API tests moved from `test_decisions.py` to `tests/test_decision_model.py` so the plan's test path is this step's.

## Production

- PR #811 merge `deb036aeefe84431b5d67ed96d5976f69ab630dc`. Its post-merge brain tests failed once (`test_chain_debounce` did not expect the new `decisions` job); fixed in PR #812.
- Released with Step 4.2: brain image `fc5dd662`, Coolify deployment `ns66d4dde1jspqtu4ihfsq4s`, drained → pinned → deployed → health ok → undrained (2026-12-02 1:02 AM EST). Release notes: the first pin to test-only commit `f067ad5a` failed (no image for a web-only commit); repinned to `fc5dd662`.
- Production, read-only check 2026-12-02 1:02 AM EST: `cmap.decision_record` exists with 29 columns and 5 indexes; `chunk_id_source_unique` present; 0 records and 0 `decisions` jobs so far (sources finishing relations queue them from now on; no bulk backfill by design).
