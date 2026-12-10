---
issue: 768
status: OPEN
repo: u2giants/theoracle
---

# Oracle #768 eval follow-ups: #546 recall scoring and the Haiku batch note (both wait on approved test questions)

Written 2026-12-10 1:50 AM EST by the Claude Code session "768 eval follow-ups" on edge-dev4 at close-nested wrap-up. This was coordinator task 6 of https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-08T2232Z-edge-dev4-claude-close-nested-oracle-coordinator.md .

## 1. Goal

Finish the two eval proofs that need an approved test question:
- (a) Score eval recall on https://github.com/u2giants/theoracle/issues/546 .
- (b) Write a counts-only note showing that a real background Anthropic (Claude API) batch succeeded.

## 2. Done-when

- At least 1 approved question is scored, and the result is posted signed on #546.
- A counts-only note under `docs/verification/` is merged. It shows at least 1 brain-created Anthropic batch succeeded (batches, succeeded, errored), plus a signed comment on #768.

## 3. Verified state (2026-12-10 1:47 AM EST)

- `cmap.eval_question`: 45 rows, 0 approved, 0 retired. These are the old 45. The 21 new idea-to-customer drafts have NOT been submitted.
- Submitting them is coordinator task 4, owned by session `768-submit-questions`. The drafts are private, never on GitHub. The method is in https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-08T2210Z-edge-dev4-claude-768-test-questions-and-pipeline-speed.md section 4.
- After submission, a named department approver must approve at least 1 question in the app. Admin approval returns 403 by design; do not bypass it.

## 4. Done by this session (all merged, live on main)

- PR #1161: the SubQ 4:05 AM EST 12-08 feedback entry is added to https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/subq-free-week.md . The file records that Albert already sent the feedback to SubQ: "already sent" on 2026-12-09. Do not send it again.
- PR #1161 and PR #1172 also recorded the authority-rule recheck; #1172 corrected one wrong point. Child session PRs #1170, #1177 and #1195 then fixed the ranking and proved it live. ERP records rank 1–10 (they were 29–38), and one is cited. See https://github.com/u2giants/theoracle/blob/main/docs/verification/context-layer-step-3-2-authority-rules.md . The authority proof is DONE.
- The DesignFlow licensing tags only apply when the 6-hour sync runs, and it isn't being scheduled while the job backlog is full. That has its own handoff: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-09T2241Z-edge-dev4-claude-768-licensing-sync-scheduling.md .

## 5. Remaining steps, in order

1. Re-check, read-only: `SELECT (retired_at IS NOT NULL), (approved_at IS NOT NULL), count(*) FROM cmap.eval_question GROUP BY 1,2`. If 0 approved, check task 4's state on #768 and stop. Never poll faster than meaningful transitions.
2. Once at least 1 question is approved, run the eval through the app's admin route. The existing `evaluate` job was failing with "no eval questions". Post scored recall, counts only, signed on #546.
3. The Haiku batch: list Anthropic batches created after 2026-12-02T23:07Z with `GET https://api.anthropic.com/v1/messages/batches`, using the Coolify-held `ANTHROPIC_API_KEY`. The key was rotated on 2026-12-09; read the live one through Coolify, never print it. Count batches, succeeded and errored. Check brain logs for `(batch)` caller labels against `Anthropic batch failed`. Write `docs/verification/<name>-anthropic-batch.md` (counts only), merge it by PR, and post signed on #768.

## 6. Traps

- Never put question text, drafts or email text on GitHub. Counts only.
- Approver names live only in private memory (`oracle-eval-question-approvers`).
- Interview translation waits up to 30 min before falling back from batch. Exempting `interview_tick` is an owner decision.
- The OpenAI flex billing proof stays `Blocked —`: no admin key with `api.usage.read` exists.
- Releases go one at a time via a signed slot comment on #768. Times in EST.

## 7. What was tried

Nothing has been tried for (a) or (b). The trigger (an approved question) never arrived. Rechecks found 0 approved at 4:53 PM, 5:28 PM and 5:59 PM EST on 12-09, and at 1:47 AM EST on 12-10.

## 8. Source handoffs

https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-08T2210Z-edge-dev4-claude-768-test-questions-and-pipeline-speed.md (not edited).

## Next-session prompt

```
Repo u2giants/theoracle, fresh worktree from main; read AGENTS.md. Read https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T0650Z-edge-dev4-claude-768-eval-recall-and-haiku-batch.md .
Goal: once at least 1 new test question is approved on /map/eval, score eval recall on #546 and merge a counts-only Anthropic batch note (signed comment on #768).
First: re-check approved count (handoff §5 step 1). Counts only on GitHub; times in EST; reply to Albert in at most 120 plain words.
```
