---
summary: "Step 4.2 proof, and the 50-record accuracy check (90% or better) required before decisions may appear in answers."
kind: proof
status: open
read-when: deciding whether to turn on BRAIN_DECISIONS_IN_ANSWERS_ENABLED, or re-sampling decision extractor precision
---

# Decision precedents in answers — precision gate

Plan `plan_context_layer_and_messy_stream_brain.md` Step 4.2, issue #768. Counts only; no names or source text.

## Rule

`BRAIN_DECISIONS_IN_ANSWERS_ENABLED` stays `false` until one function's extracted records pass a blind review: a random sample of 50 records, each checked for (a) the quote is a real decision, approval, exception or override, (b) the decider is right (or rightly empty), (c) the subject is right. At least 45 of 50 (90%) must be fully correct. Below that, fix the extractor and re-sample; the bar is never lowered.

## Pilot

Queue one worker job `decisions` with payload `{"function_id": "<id>", "limit": 200}`. The worker processes eligible sources and attempts to embed extracted decisions. After the job finishes, record how many decisions it wrote, then draw 50 records at random with `ORDER BY random()` from `cmap.decision_record` for that function. The first sample failed; the results are below.

| Date (EST) | Function | Records extracted | Sampled | Correct | Result |
|---|---|---|---|---|---|
| 2026-12-24 12:10 PM | Licensing | 2,034 | 50 | 19 | **FAIL** (bar 45) |

An independent reviewer that had not seen any other marks graded the sample. Failures by check (a row can fail more than one): quote or kind 12, decider 12 (2 more unproven), subject 19. Main causes:

1. **Subject lost on save (15 rows).** The extractor named a subject, but only a link to an existing map entity was stored. In 576 of the 589 Licensing records with no subject, the stored extractor reply holds one; 139 deciders were lost the same way. Fixed by `096_decision_names.sql`, which keeps the names as written and fills older records from the stored replies with no model call.
2. **Routine steps, status notices or requests recorded as decisions (9 rows).** Needs an extractor instruction change, then a new pilot extraction and a new sample.
3. **Repeated copies.** 12 of the 50 rows were two standing notices quoted across email threads. Without them the score is 10 of 38. The bar stays 45 of 50 records drawn at random, copies included; report the score without copies beside it, never instead of it.

## Current state

Flag **off** in production at the 2026-12-02 1:02 AM EST check. `/decisions` and `/map/decisions` can list records already in the ledger independently of this flag. `/answer` receives no precedents while the flag is off. When enabled, scoped answers can select matching records from any routed function and matching records without a function. The pilot measures extraction accuracy for one function only.

## Step 4.2 shipped

- PR #812 merge `fc5dd662a0bb9c09f0980d9c81f74e04754542c4` (brain tests green); PR #813 merge `f067ad5a6a4cd5e8827f70828799c270b07c32ca` fixed the one browser test the new seed disturbed. CI run `46819970645`: brain tests and company map browser test both green.
- Tests: `apps/brain/tests/test_decisions.py` (`test_decision_precedent_surfaced_in_answer_with_tag`, `test_reverted_decision_excluded_unless_history`, `test_decisions_absent_from_answers_when_flag_off`, `test_related_precedents_share_subject_or_function_and_are_not_later`, `test_policy_stale_flag_when_policy_source_superseded`, `test_decision_lifecycle_patch_supersedes`), `tests/test_answer.py`, `tests/test_api_auth.py`; `pnpm lint` and `pnpm typecheck` clean; Playwright `apps/web/tests/map.spec.ts` renders `/map/decisions`, screenshot `apps/web/tests/__screenshots__/map/22-decisions.png` (checked by eye: quote, source chip, "policy changed since" badge).
- Live 2026-12-02 1:02 AM EST: brain image `fc5dd662`, Coolify `ns66d4dde1jspqtu4ihfsq4s`; `GET /decisions` answers (401 without a user, was 404 before); `/map/decisions` redirects to sign-in.
