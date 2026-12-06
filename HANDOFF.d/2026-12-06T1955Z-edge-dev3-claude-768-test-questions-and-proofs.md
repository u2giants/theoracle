---
issue: 768
status: OPEN
repo: u2giants/theoracle
---

# Oracle #768: new idea-to-customer test questions, approver note, and the live proofs that wait on approvals

Consolidated 2026-12-06 (about 2:55 PM EST) from edge-dev3 handoffs while that machine is replaced by Windows 11. Self-contained. Mostly waits on the reading work in the sibling handoff `768-reading-and-collection`.

## 0. Owner decisions (Albert only)

Put this to Albert in ONE message before starting; never add technical approvals.

**Blocking**
1. Send the approver note. 0 of 45 test questions are approved. Only each department's chosen approver can approve (the admin account gets HTTP 403, proven 2026-12-03). The forwardable note was written in a separate approver-page session's chat and may need rewriting. The page is https://oracle.designflow.app/map/eval. Recommendation: wait until the new question set (Task 1) replaces the old 45, then send the note once; otherwise approvers spend effort on questions about to be retired.

**Settled, do not re-ask**
- 2026-12-03 8:30 PM EST Albert: "i want to redo the test questions after the system has a better idea of what's going on. which means processing all the emails and teams chats that are coming in as well as the clickup activity" (https://github.com/u2giants/theoracle/issues/768#issuecomment-7397910657). This is Task 1's trigger.
- 2026-12-02 2:03 PM EST Albert redirected 100% of attention to teaching Oracle the idea-to-customer flow; the ERP order import, Phase 9 live proof and real product trace are PAUSED until he un-pauses.
- 2026-12-02 Albert on authority: ERP is authoritative for invoice/SO/PO/shipment; DesignFlow PLM for design and licensing. Implemented as 9 live rules (PR #880).
- Milestone/production-tracking data is defunct (stays empty).
- Do not ask department heads to approve the old 45. Quality check https://github.com/u2giants/theoracle/issues/546 stays red by design until the new set exists.
- Never change the OpenRouter guardrail. Counts only on GitHub; the approver list lives in private memory, never the repo.

## 1. Goal

Replace the 45 eval (test) questions with a new per-department set about the idea-to-customer flow (design, licensing approval, sampling, production, shipping, customer); get them approved by the departments' named approvers; then use the first approved questions to prove (a) the eval recall score, (b) a real background Anthropic batch, (c) an authority-rule conflict.

## 2. Done-when

- New set visible on `/map/eval`, old 45 retired, counts on #768; Albert told the approver note can go out.
- At least 1 approved question scored; result on https://github.com/u2giants/theoracle/issues/546 .
- Counts-only note under `docs/verification/` shows at least 1 brain-created Anthropic batch succeeded, merged, plus a signed #768 comment.
- Authority proof page https://github.com/u2giants/theoracle/blob/main/docs/verification/context-layer-step-3-2-authority-rules.md shows one resolved conflict (or the blocker with count and date is recorded on #768).

## 3. Verified state (2026-12-06, 2:55 PM EST)

- Task 1 not started. Trigger not yet met when last measured (unread email/Teams: 1,542 at 11:46 PM EST on 12-03; at 2:19 PM EST on 12-06 the relations queue was 0 and email failed 577 / partial 1,351, teams failed 51 / partial 43; handled in the sibling handoff). ClickUp status history loaded for 13,278 of 13,303 tasks.
- 0 approved eval questions. Existing queued `evaluate` job fails "no eval questions". Approving as admin: 403 by design (15 of 15 calls), do not bypass.
- Anthropic batch: PR https://github.com/u2giants/theoracle/pull/887 merged (53db5648), live since 2026-12-02 6:07 PM EST (main 0f350456). Direct test with the live key: 1 batch, 1 succeeded, 182 s. Real brain jobs have produced 0 batches since release (rechecked 2026-12-06 2:25 PM EST). Only the `answer` seat is Haiku; background paths to it are interview tick translation, interview follow-ups/profile, and the `evaluate` job; interview jobs have not run for days. Status: https://github.com/u2giants/theoracle/issues/768#issuecomment-7385178443 .
- Authority rules: 9 live via `POST /authority-rules`. DesignFlow records readable since popcre/shared-db PR 7423 (merged 2026-12-02 11:41 PM EST); the earlier "0 designflow sources" blocker may have changed. `order_history` stays blocked while ERP orders are paused.
- OpenAI flex tier: proof Blocked (issue https://github.com/u2giants/theoracle/issues/884 closed, code proven by tests; needs an OpenAI admin key with `api.usage.read`, none exists in `vibe_coding`; never ask Albert to create one; report `Blocked —`).

## 4. Remaining steps, in order

1. **New question set** (after the sibling handoff's Tasks 1, 3 and 4 are done; Albert's trigger counts email, Teams and ClickUp as processed). Re-measure the unread backlog (read-only query: `cmap.source` origin email/teams_chat with `read_state` not in read/skipped; target under about 2% with no batch older than 24 h). If not near zero, report the count on #768 and stop. If near zero: draft per-department questions with admin `POST /eval/drafts` (see https://github.com/u2giants/theoracle/blob/main/docs/verification/context-layer-step-5-5-eval-approvers.md), grounded in the idea-to-customer flow and sorted by department; retire the old 45 via the app's own eval routes (no SQL). Admin calls need `x-brain-token` (1Password `vibe_coding`, item "Oracle Brain shared token", via `op_run`) plus `x-user-id` of an active admin. Then tell Albert the approver note can go out.
2. **Eval recall scoring (#546)** once 1 or more questions are approved: run the eval, post scored recall.
3. **Haiku batch proof** after an approved-question eval run or an interview tick: list Anthropic batches created after 2026-12-02T23:07Z (`GET https://api.anthropic.com/v1/messages/batches` with the Coolify-held `ANTHROPIC_API_KEY`), record counts only (batches, succeeded, errored), check brain logs for `(batch)` caller labels vs `Anthropic batch failed` warnings; write the counts-only note, merge by PR, post signed on #768. Risk: interview translation waits up to 30 minutes before falling back; if that noticeably delays tick sends, exempting `interview_tick` is an owner decision.
4. **Authority-rule proof:** count `cmap.source` rows with origin `designflow` and `order_history`. If designflow has sources, find one real conflict where the designflow rule wins and add a counts-only note to the proof page by PR; if still 0, record the count and date on #768.
5. Status line only: OpenAI flex proof `Blocked —` (above).

## 5. Traps and learnings

- Waiting for a background job to prove batch pricing: none ran in 3 days. Don't poll; the trigger is approvals or interview jobs.
- Approving seed questions via the admin route returns 403 by design (Step 5.5 owner ruling). Do not bypass.
- The approval model is per-department: only the named approver can approve, edit or retire their department's questions; a Product Design question covering both divisions goes to the licensed-division approver. Names are in the private Claude memory note `oracle-eval-question-approvers` on the machine where Albert gave them (edge-dev3); that memory is not on the Windows machine. If missing, ask Albert once, in one message.
- Nothing in the earlier plan review should be re-proposed: concept owners, decision lineage, scheduled regression and retention windows were rejected (already in the plan, or contradicting Albert). Do not add revision lists to the plan; edit the step.
- `ai-doc-safety` fails repository-wide on pre-existing content, so prose PRs were merged without it passing; not fixed.
- Do not hold more than 30 minutes anywhere. Production writes only through the app's admin routes. Staff review stays last.
- Reply style for Albert: at most 120 words, plain words, Still open block, EST.

## 6. Source handoffs replaced

- 2026-12-06T1925Z-edge-dev3-claude-768-new-test-questions.md
- 2026-12-06T1925Z-ahazan-claude-haiku-batch-proof.md
- 2026-12-06T1924Z-edge-dev3-claude-close-nested-768-front-half.md (Tasks 5 to 8; Tasks 1 to 4 are in `768-reading-and-collection`)

## 7. Windows notes

Nothing Linux-only. `x-brain-token` is injected with `op_run` (1Password MCP), not the `op` CLI. TZ trick in Git Bash does not work; compute EST as UTC minus 5.

## Next-session prompt

```
Repo: u2giants/theoracle (Albert Hazan's Oracle company-brain project). Fresh worktree off main; read AGENTS.md first.
Read this handoff from the repo's HANDOFF.d on GitHub: the file named *-edge-dev3-claude-768-test-questions-and-proofs.md (ask for the path if not found). Also read the sibling *-768-reading-and-collection.md; this work starts only after its reading tasks.
Issue: https://github.com/u2giants/theoracle/issues/768 (also #546 for eval recall).
First: put the section 0 owner list to Albert in one message, then re-measure the unread email/Teams backlog (read-only) and report the count on #768. Start the new question set only when the backlog is near zero. Never ask Albert for technical approvals; 120 words max, plain words, times in EST.
```
