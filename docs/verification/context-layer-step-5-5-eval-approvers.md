---
summary: "Step 5.5 proof: eval gate recall thresholds, eval drafts from applied correction notes, department-scoped approvers (050); tests, migration counts, live state."
kind: proof
status: done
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
- `daily_stream_anomalies` now always includes the latest gate result (`eval_gate_result`). On an otherwise quiet day, an existing run still produces a daily feed entry and can use the configured summary budget. A failed result appears once, with `accepted: false`.
- `/map/eval`: an approver table (admin), the department and "no approver set" on each question, and approver-only Approve/Edit/Retire buttons.

## Tests

`tests/test_eval_approvers.py` (7 named + 2 extra), `tests/test_eval_gate.py` (3 named + 1), `tests/test_eval_draft.py` (2 named), plus `test_schema.py`, `test_api_auth.py`, `test_prompts.py`, `test_eval_admin.py`, `test_eval_fixture.py`. The Playwright test `map.spec.ts` takes the screenshot `15b-eval-approvers.png`.

## Production counts before migration (2026-12-02 3:48 AM EST)

45 questions, 0 approved, 0 with exactly one legacy department. So the reset touches 0 rows and the backfill scopes 0 rows. Every existing question must get its department set on `/map/eval` before an approver can approve it.

## Release (2026-12-02)

- CI: PR #855 merged as `799f2ee8`. Brain tests and the browser test passed in run `46848479404`. The image build for `799f2ee8` passed.
- Before release: no Coolify deployment was in progress. Workers were drained at 4:45 AM EST. The one running job (`meeting_sweep`) was allowed to finish, and the release waited for 0 running jobs.
- Release: set `BRAIN_IMAGE_TAG=799f2ee8c7b6db704f926ee8003f75e45074c3e8`. Coolify deployment `uyfronw84jfacq9czwu2roix` finished. Health returned `ok`, `db` and `graph` all true. The drain was still on after restart and was turned off at 4:58 AM EST.
- Migration is live in production: `cmap.eval_approver` exists and `eval_question` has all 5 new columns. 0 questions were approved before release, so the reset changed 0 rows. 0 questions were scoped by the backfill, because none had exactly one legacy department.
- Approvers were entered through the admin route `PUT /eval/approvers` (as an admin user, not SQL). All 13 departments now have a default approver: 15 rows covering 9 people, with one department split into two divisions. No names are recorded here.

## Live scoring proof: pending

The plan's live proof is a `Brain quality` run with scores per department. It cannot run yet, for two reasons:
1. No eval question has a department yet (0 of 45). Questions must get a department on `/map/eval` before an approver can approve them.
2. Issue #801: the AI provider account blocks every model, so live answers fail.
