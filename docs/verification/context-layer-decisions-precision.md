---
summary: "Step 4.2 proof and precision gate for decision precedents in answers: single-function pilot, 50-record blind sample, >= 90% required before BRAIN_DECISIONS_IN_ANSWERS_ENABLED is turned on."
kind: proof
status: in-progress
read-when: deciding whether to turn on BRAIN_DECISIONS_IN_ANSWERS_ENABLED, or re-sampling decision extractor precision
---

# Decision precedents in answers — precision gate

Plan `plan_context_layer_and_messy_stream_brain.md` Step 4.2, issue #768. Counts only; no names or source text.

## Rule

`BRAIN_DECISIONS_IN_ANSWERS_ENABLED` stays `false` until one function's extracted records pass a blind review: a random sample of 50 records, each checked for (a) the quote is a real decision, approval, exception or override, (b) the decider is right (or rightly empty), (c) the subject is right. At least 45 of 50 (90%) must be fully correct. Below that, fix the extractor and re-sample; the bar is never lowered.

## Pilot

How to run: queue one worker job `decisions` with payload `{"function_id": "<id>", "limit": 200}`; then draw 50 records at random with `ORDER BY random()` from `cmap.decision_record` for that function.

| Date (EST) | Function | Records extracted | Sampled | Correct | Result |
|---|---|---|---|---|---|
| _pending_ | | | | | not yet run |

## Current state

Flag **off** in production (checked 2026-12-02 1:02 AM EST). `/decisions` and `/map/decisions` work fully; `/answer` gets no precedents.

## Step 4.2 shipped

- PR #812 merge `fc5dd662a0bb9c09f0980d9c81f74e04754542c4` (brain tests green); PR #813 merge `f067ad5a6a4cd5e8827f70828799c270b07c32ca` fixed the one browser test the new seed disturbed. CI run `46819970645`: brain tests and company map browser test both green.
- Tests: `apps/brain/tests/test_decisions.py` (`test_decision_precedent_surfaced_in_answer_with_tag`, `test_reverted_decision_excluded_unless_history`, `test_decisions_absent_from_answers_when_flag_off`, `test_related_precedents_share_subject_or_function_and_are_not_later`, `test_policy_stale_flag_when_policy_source_superseded`, `test_decision_lifecycle_patch_supersedes`), `tests/test_answer.py`, `tests/test_api_auth.py`; `pnpm lint` and `pnpm typecheck` clean; Playwright `apps/web/tests/map.spec.ts` renders `/map/decisions`, screenshot `apps/web/tests/__screenshots__/map/22-decisions.png` (checked by eye: quote, source chip, "policy changed since" badge).
- Live 2026-12-02 1:02 AM EST: brain image `fc5dd662`, Coolify `ns66d4dde1jspqtu4ihfsq4s`; `GET /decisions` answers (401 without a user, was 404 before); `/map/decisions` redirects to sign-in.
