---
summary: "Step 5.5 proof: eval gate recall thresholds, eval drafts from applied correction notes, department-scoped approvers (050); tests, migration counts, live state."
kind: proof
status: in-progress
read-when: continuing plan_context_layer_and_messy_stream_brain.md after Step 5.5, or changing eval approval, the eval gate, or eval drafting
---

# Step 5.5: eval approvers, recall gate and correction drafts (verification)

Issue #768, plan Step 5.5. Synthetic fixtures only. No approver names are in the repository.

## Shipped

- `050_hybrid_lexical_and_trace.sql` (idempotent): `eval_question` gains `function_id`, `division`, `approved_by`, `draft_origin`, `draft_source_id`. New table `cmap.eval_approver` with one row per (department, division) and at most one default per department. It seeds no rows. The backfill sets `function_id` only when the legacy `function` list has exactly one known department. Approvals with no `approved_by` are reset.
- `brain/api/eval.py`: approve, retire, and edit or delete of an approved question now succeed only for the department's designated approver. Being an admin is not enough. Unscoped questions get 409 ("split it"). A department with no approver gets 409 ("no approver set"). New routes: `GET`/`PUT /eval/approvers` (admin), `GET /eval/me` and `POST /eval/drafts` (admin).
- `brain/eval/gate.py`: the old rules are unchanged. New rule: the run fails when the run average of `retrieval_recall` or `budget_survival_recall` drops by more than 0.10 against the last accepted run. A run with no earlier recall passes. A run stopped at its spend cap fails. The summary shows scores per department.
- `brain/eval/run.py`: `brain_eval_max_usd_per_run` (default $2.00) stops the run and stores it as failed with the reason. Scores per department are stored in `models.department_scores`.
- `brain/eval/draft.py` (job `eval_draft`, weekly or on demand, uses the `intake_gate` seat, refuses the frontier model, capped by `BRAIN_INTAKE_MAX_USD` and 30 minutes): turns each applied correction note into one unapproved draft. The correction text goes in as DATA (`prompts/eval_draft.md`).
- `daily_stream_anomalies` now always includes the latest gate result (`eval_gate_result`).
- `/map/eval`: an approver table (admin), the department and "no approver set" on each question, and approver-only Approve/Edit/Retire buttons.

## Tests

`tests/test_eval_approvers.py` (7 named + 2 extra), `tests/test_eval_gate.py` (3 named + 1), `tests/test_eval_draft.py` (2 named), plus `test_schema.py`, `test_api_auth.py`, `test_prompts.py`, `test_eval_admin.py`, `test_eval_fixture.py`. The Playwright test `map.spec.ts` takes the screenshot `15b-eval-approvers.png`.

## Production counts before migration (2026-12-02 3:48 AM EST)

45 questions, 0 approved, 0 with exactly one legacy department. So the reset touches 0 rows and the backfill scopes 0 rows. Every existing question must get its department set on `/map/eval` before an approver can approve it.

## Live proof

See the signed #768 comment for the release, the migration check and the approver-entry counts.
