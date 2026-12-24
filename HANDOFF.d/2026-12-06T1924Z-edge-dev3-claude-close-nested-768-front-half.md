---
issue: 768
status: OPEN
owner: claude/theoracle-coordinator-4ff7a0 (coordinator chat a0e6a05c-8944-42f2-8cab-d0e6fb5b3905, edge-dev3)
summary: "Close-nested coordinator handoff Oracle #768 after the 2026-12-02..06 'front half first' run: idea-to-customer flow live, reading backlog fixed; 8 tasks carry forward."
kind: handoff
read-when: coordinating or finishing issue 768 (idea-to-customer flow, reading health, new test questions, collection check)
---

# Coordinator handoff: Oracle #768, 2026-12-02 → 2026-12-06 "front half first" run

Predecessor: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-02T1705Z-edge-dev3-claude-close-nested-768-phase9.md
(kept, not deleted: its sections 4, 5 and the sub-agent blocks hold dead ends that exist nowhere else, and its Tasks 2–4 are paused by the owner, not finished. Read its section 4 before touching shared-db or Phase 9.)

## 0. Business decisions only the owner can make

The next coordinator must put this whole list to Albert in ONE message before starting work. Never add technical approvals.

**Blocking**
1. **Send the approver note.** 0 of 45 test questions are approved. Only each department's chosen approver can approve (the admin account is refused, HTTP 403, proven 2026-12-03). The forwardable note is in the approver-page session's chat. The page is https://oracle.designflow.app/map/eval. This blocks Task 6 and Task 7 below. **Recommendation:** wait until Task 5 replaces the old 45 with the new idea-to-customer set, then send the note once for the new set. Otherwise approvers spend effort on questions that are about to be retired.

**Already settled: do NOT re-ask**
- 2026-12-02 2:03 PM EST, Albert: "i don't think the ERP orders ... will teach the oracle about our company process the the flow of an item from idea to handing it over to the customer. That understanding is the first step and what i want to focus 100% of our attention on". Effect: predecessor Tasks 2–4 (order import, Phase 9 live proof, real product trace) are **paused**. Do not start them unless Albert un-pauses.
- 2026-12-02, Albert on authority: "The ERP is our transactional system so if it has to do with an invoice, an SO, a PO, a shipment Coldlion ERP is authoritative. But something to do with design or licensing the dflow plm should be authoritative most of the time". Implemented as 9 live authority rules (PR 880).
- 2026-12-02 8:26 PM EST, Albert: "i don't know what milestone data is, but if it has to do with tracking the production process, that is defunct. we now do that natively in designflow". The milestone table stays empty by design.
- 2026-12-03, Albert chose to **keep the OpenAI discount (batch) route** for the reading step instead of paying about double for speed. Do not switch it.
- 2026-12-03 8:30 PM EST, Albert: "i want to redo the test questions after the system has a better idea of what's going on. which means processing all the emails and teams chats that are coming in as well as the clickup activity" (https://github.com/u2giants/theoracle/issues/768#issuecomment-7397910657). This is Task 5's trigger.
- Never change the OpenRouter guardrail (it blocks GLM 5.4; leave it). Keep private records (names, email or chat text) off GitHub. Counts only.

## 1. What this application is

Oracle (repo https://github.com/u2giants/theoracle) is POP Creations' internal "company brain". It reads company email, Teams chats, ClickUp tasks, DesignFlow PLM records and the ERP (via the shared POP database), and builds a company map plus a question-answering consultant.
- Web app (Next.js on Vercel): https://oracle.designflow.app. Key pages: `/map/flows` (item journey), `/map/eval` (test-question approval). MCP endpoint `/api/mcp/mcp`.
- Brain (Python worker plus API on Coolify): https://oracle-brain.designflow.app, health at `/health` (returned `{"ok":true,"db":true,"graph":true}` 2026-12-03 10:12 PM EST).
- Data: Supabase project with schema `cmap` (Oracle's own tables, e.g. `cmap.source` with `origin` and `read_state`) plus read-only access to the shared POP database (popcre/shared-db).
- Tracking issue for all this work: https://github.com/u2giants/theoracle/issues/768. Plan STATUS: https://github.com/u2giants/theoracle/blob/main/AGENTS.md routes to it. Read AGENTS.md first.

## 2. What this session set out to do, and why

The session was a pure coordinator: it ran the predecessor handoff's Tasks 1–7 as nested Opus 5.5 low-effort sessions and did no task work itself. Partway through, Albert redirected 100% of attention to teaching Oracle the idea-to-customer flow (quote in §0). The run then added Task A (a self-explaining approval page), Task B (trusted-source rules) and Task C (the item journey). Task B grew sub-helpers for the full ClickUp history load, the failed email and Teams reads, wider mailboxes, and background batch pricing.

## 3. Current state: what is true right now (verified 2026-12-06 2:24 PM EST)

All PRs below were verified `MERGED` on GitHub by the coordinator. "Live" claims are the children's verified reports. The coordinator spot-checked brain health and the PR 928 merge.

**Landed and live**
- Task 1, Oracle reader row access to the seven order tables: https://github.com/popcre/shared-db/pull/7396 and https://github.com/popcre/shared-db/pull/7421 merged. Production applied (run 46960195730, 2026-12-02 3:09 PM EST). Live row counts as `oracle_directory_reader` were 117,819 / 99,939 / 98,976 / 3,680 / 25,167 / 16,568, with milestone 0 (defunct, per §0). shared-db #7378 is closed.
- Task 6, retry-failed dedupe: PRs https://github.com/u2giants/theoracle/pull/876, /881 and /886 are merged, released at main 0f350456 2026-12-02 6:07 PM EST, and the plan files are deleted.
- Task A, approval page: PRs /879 and /882. The plain-English approver guide is live, and the admin sees a "Goes to:" line on all 45 questions.
- Task B, trusted-source rules: PR /880. GET `/authority-rules` lists 9 rules.
- Task C, item journey: PRs /888, /901, /907 plus https://github.com/popcre/shared-db/pull/7423. The live item-journey answer cites all three DesignFlow stages (design, licensor concept approval, licensor sample approval). `/map/flows` shows the full journey. Summaries are at https://github.com/u2giants/theoracle/issues/768#issuecomment-7368935610 and #issuecomment-7368956252.
- ClickUp full history: PRs /885, /897, /906. Real step history now covers 13,278 of 13,303 tasks (49,807 history steps plus 34,411 steps inferred from dates). The ClickUp webhook is registered, and live events are arriving.
- Wider mailboxes and readers: PRs /900, /902, /903, /904, and /905 (a test that guards start-up schema rules against drift).
- Reading speed: PRs /890, /896, /910, /911, /912, /914, /928 (dedicated relations workers and 4× bigger message batches), plus 8 sorting/reader workers set at 10:45 PM EST 2026-12-03. Recorded unread counts: 2,377 → 1,576 → 1,542 (10:43 PM → 11:46 PM EST Dec 3, posted on #768). At 2:19 PM EST 2026-12-06 the backlog had cleared: 1 email extracting, 0 relations queued or running.
- Background batch pricing: PR /887 (Anthropic batch for Haiku/Luna) and issue #884 (OpenAI flex tier). A test Anthropic batch succeeded in about 3 minutes on 2026-12-03.
- Process-chart model bake-off: seven models read all 71 arrows correctly (Claude Sonnet 5.5, Opus 5.5, Fable 5.2, GPT 6.2 Astra, GPT 6.2 Sol, Gemini 4 Hydrogen, Gemini 4 Neon). DeepSeek scored 30–33 on every host. GLM 5.3 full doesn't take images, GLM 5.3 Flash timed out, and GLM 5.4 is blocked by the guardrail. Gemini 4 Hydrogen's write-up was ingested as source `ab2351ec` (2026-12-03 2:43 PM EST).

**Not done (see §6)**
- Leftover reads at 2:20 PM EST 2026-12-06 in `cmap.source`: email failed 577, partial 1,351; teams_chat failed 51, partial 43.
- Source `ab2351ec` has `read_state=partial`, and `/answer` does not retrieve it.
- Phase 1 24-hour collection check FAILED at its 2026-12-03 12:05 AM EST run: https://github.com/u2giants/theoracle/issues/768#issuecomment-7368372468. It has not been rerun since. The fix card proposed then was never started.
- ClickUp proof page and path map have not been written.
- New test-question set has not been started (trigger in §0).
- Real background Haiku batch job: none has run (interview jobs idle, 0 approved questions).
- OpenAI flex tier is unproven live (no admin key).
- Eval recall scoring (#546): nothing to score (0 approved).
- Authority-rule conflict proof: none shown yet.

## 4. Everything we tried that did NOT work

1. **Waiting for a background job to prove batch pricing.** None ran in 3 days. A direct test batch proved the route works, but not real use. Approving questions as admin to trigger eval jobs fails with 403 by design.
2. **OpenAI usage records for proving the flex tier.** Both OpenAI keys in 1Password `vibe_coding` are regular keys. The first is refused for usage, and the second returns empty. Usage by `service_tier` needs an admin key with `api.usage.read`.
3. **OpenAI batch with a 30-minute wait.** OpenAI's discount batch often doesn't start work inside Oracle's 30-minute wait, so reads stalled at 938. The fix (PR 928) decoupled new mail from batch waits and enlarged batches. It did not shorten the wait. Never add a wait longer than 30 minutes (standing rule).
4. **Two sorting (classify) workers.** New mailboxes (PR 900) brought in mail faster than 2 workers could sort it, and the backlog grew from 1,545 to 2,377 in 30 minutes. Raising to 8 fixed it.
5. **Child reports with wrong times.** One helper reported a change "at 10:50 PM EST" at 10:46 PM. Always make children compute times from `TZ=America/New_York date` and verify against the live service.
6. **Children going idle after promising a timed recheck.** Nothing wakes an idle session. Tell children to run a bounded background wait (30 minutes or less) themselves.
7. **Shared-db close-out check** falsely reported a "malformed claim issue" and hung. Filed and closed as https://github.com/popcre/ai-devops/issues/3099. It ran clean for this coordinator 2026-12-06 (`ok:true`, 0 claims).
8. Hand-written loops over `gh pr view` are blocked by the pr-poll-guard hook. Use one `gh pr list --json` query or `bin/ai-pr-wait`.

## 5. Root causes and key findings

- The reading pipeline has three stages: classify (sort), extract, relations. Relations uses the OpenAI batch (discount) route per Albert's ruling. Throughput limits came first from too few classify workers, then from batch latency. Both are now handled, but the leftover failed/partial counts (§3) were never grouped by cause.
- `read_state` values include `skipped` (marketing/junk, deliberate). PR 905 adds a CI test that fails if two start-up schema steps disagree on allowed values.
- The approval model is per-department: only the named approver can approve, edit or retire their department's questions.
- DesignFlow records are now readable (shared-db 7423). The authority-rule proof was blocked on "0 designflow sources" as of 2026-12-02, so that may have changed. Check before calling it blocked.

## 6. Exact next steps (open tasks; coordinator starts one nested session per task)

Every task works from a fresh branch off `main` in its own worktree, opens a PR, proves done-when live, posts counts-only evidence on #768 (signed), then runs wrap-up. Releasing the brain uses the #768 release slot ("taking the release slot", drain, deploy, health, undrain, "released").

### Task 1: Fix the leftover failed and partial email/Teams reads
State: at 2:20 PM EST 2026-12-06, email failed 577 / partial 1,351 and teams_chat failed 51 / partial 43, with 0 extracting or queued.
Next action: group failed and partial rows in `cmap.source` by origin and error cause (counts only). Find the root cause in the brain reader code, fix it by PR, release, then re-read through the app's own retry path. That path deduplicates since PR 881, so never hand-insert jobs.
Done when: failed+partial is under about 3% per origin, and the counts are posted on #768.
Issue: https://github.com/u2giants/theoracle/issues/768. Branch: fresh from main. Blockers: none.

### Task 2: Make Oracle cite the verified process-chart reading
State and full detail: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-06T1925Z-edge-dev3-claude-768-process-chart-reading.md (follow it).
Next action: find why source `ab2351ec` is `read_state=partial` and why `/answer` doesn't retrieve it, then fix by PR.
Done when: a live `/answer` on the PPS-audit question cites `ab2351ec`, names the responsible person's role, and describes the re-sampling loop.
Issue: #768. Branch: fresh from main. Blockers: none. It may share reader code with Task 1, so run it after Task 1 merges, or coordinate files.

### Task 3: Rerun the Phase 1 24-hour clean collection check, and fix what fails
State: FAIL at the 2026-12-03 12:05 AM EST run (delta_done 25 of 40 needed; 1 stuck backfill; 12 of 39 ClickUp partitions about 122 minutes behind). Query and pass rules: https://github.com/u2giants/theoracle/issues/768#issuecomment-7335849175. Result: #issuecomment-7368372468. Since then, the ClickUp webhook and history load (PRs 897, 906) and the reader changes have shipped, but no one has rerun the check.
Next action: run the query now for the last 24 hours. If it passes, post a signed PASS. If it fails, find why deltas finish at about half the 30-minute rate, clear any stuck job, fix the ClickUp lag by PR, release, and restart the 24-hour window from the release.
Done when: a signed PASS comment on #768 for a full 24-hour window.
Branch: fresh from main. After: Task 1 (avoid release-slot contention). Blockers: none.

### Task 4: ClickUp proof page and path map
Next action: (a) write a counts-only proof under https://github.com/u2giants/theoracle/tree/main/docs/verification covering Oracle's 13,303 task headers vs ClickUp's 13,299 unique tasks, read % from `cmap.source` origin `clickup` (needs 98% or more read; check `read_state` counts first), and path event counts by kind. (b) Summarize common status paths and side routes per list/space from `cmap.clickup_task_event` (kinds history and webhook), counts only.
Done when: the proof PR is merged, a #768 comment links it, and the path summary is delivered to Albert in plain words.
Branch: fresh from main. Blockers: none.

### Task 5: New idea-to-customer test-question set (after Tasks 1, 3 and 4)
Full detail: https://github.com/u2giants/theoracle/blob/3dd8286ef87d7afc3c74b9d6927dee8c4a9ec99b/HANDOFF.d/2026-12-06T1925Z-edge-dev3-claude-768-new-test-questions.md.
Trigger (Albert, §0): email, Teams and ClickUp have been processed. Treat that as Task 1 done-when met, Task 3 PASS, and Task 4 read % at 98% or more.
Next action: draft per-department questions on the idea-to-customer flow via POST `/eval/drafts`, and retire the old 45 via app routes.
Done when: the new set is visible on `/map/eval`, the old 45 are retired, and counts are on #768. Then tell Albert the approver note can go out (§0 item 1).
Branch: fresh from main.

### Task 6: Prove a real background Haiku job ran through Anthropic batch (after approvals or an interview tick)
Full detail: https://github.com/u2giants/theoracle/blob/3dd8286ef87d7afc3c74b9d6927dee8c4a9ec99b/HANDOFF.d/2026-12-06T1925Z-ahazan-claude-haiku-batch-proof.md.
Next action: after the first approved-question eval run or interview tick, count Anthropic batches created after 2026-12-02T23:07Z and write a counts-only verification note.
Done when: the note is merged and a signed #768 comment shows at least 1 brain batch succeeded.
Blocker: no background Haiku job runs until questions are approved (§0 item 1) or interview jobs resume. The coordinator starts this only when one of those happens.

### Task 7: Eval recall scoring (after approvals)
Issue: https://github.com/u2giants/theoracle/issues/546. Next action: once 1 or more questions are approved, run the eval and post scored recall.
Done when: at least 1 approved question is scored, and the result is on #546.
Blocker: 0 approved.

### Task 8: Authority-rule live proof
Proof page: https://github.com/u2giants/theoracle/blob/main/docs/verification/context-layer-step-3-2-authority-rules.md.
Next action: count `cmap.source` rows with origin `designflow` (now readable since shared-db 7423) and `order_history`. If designflow has sources, find one real conflict where the designflow rule wins, and add a counts-only note to the proof page by PR.
Done when: the proof page shows one resolved conflict. If there are still 0 sources, record the blocker with the count and date on #768. `order_history` stays blocked while ERP orders are paused (§0).
Branch: fresh from main.

### Blocked (no task; carry as a status line)
- OpenAI flex tier live proof (issue https://github.com/u2giants/theoracle/issues/884, closed with code proven by tests). This needs an OpenAI admin key with `api.usage.read`, and none exists in `vibe_coding`. The AI must not ask Albert to create one. Report `Blocked —`.

## 7. Constraints and gotchas in force

- Albert's reply style: at most 120 words, plain words, a **Still open** block, no jargon or paths, times in EST.
- Never push to protected `main`. Use branch, PR, merge yourself. Advisory AI review never blocks.
- Shared-db changes are claim-first via `shared-db-change`. Production goes only through automatic promotion (hourly at :23). Run `ai-shared-db-closeout-check` before closing any shared-db session.
- One brain release at a time through the #768 release slot. A child whose background watch dies can hold the slot for hours (happened 2:59–6:04 PM EST 2026-12-02), so check the slot when releases stall.
- No hand-written PR polling loops (hook-blocked). No waits over 30 minutes.
- Counts only on GitHub. Never paste email or chat content, people's names tied to records, or the approver list (approvers live in private memory, not the repo).
- Never change the OpenRouter guardrail.

## 8. Access and environment

- `gh` is authenticated as `u2giants` on edge-dev3. Supabase MCP (`supabase-oracle`) is available for reads. Trigger.dev MCP is available. Vercel MCP is read-only.
- Secrets live in 1Password vault `vibe_coding` (OpenAI keys: 2 regular, no admin. Anthropic, GLM and OpenRouter keys are there per https://github.com/u2giants/theoracle/blob/main/AGENTS.md).
- Brain health: https://oracle-brain.designflow.app/health.

## 9. Open questions and risks

- (2026-12-06) The leftover failed/partial reads may share a cause with source `ab2351ec` being partial. Tasks 1 and 2 may converge.
- (2026-12-06) The collection check has not run for 3 days. The ClickUp changes may have fixed the lag, or the new mailboxes may have added load. Unknown until Task 3 runs.
- (2026-12-03) The OpenAI batch can take up to a day. Read counts drop in steps when batches return, so a single flat count is not proof of a stall.
- Risk: approvers receive the note before Task 5 retires the old 45 and waste effort (see §0 recommendation).

## Tree closed

| Session | Final state | Branch / worktree |
|---|---|---|
| #768 Task 1: Oracle reader row access (local_8e0704cf) | done, no open tasks | shared-db branches landed; worktree clean |
| #768 Task 6: retry-failed dedupe + #884 (local_9c2b4189) | done; flex proof blocked | landed; worktree mystifying-shamir-42d208 clean |
| #768 Task 7: remaining pending proofs (local_8ac1f101) | done; items carried as Tasks 6/7 | claude/upbeat-ritchie-d45b29, no commits, removable |
| #768 Task A: approval page (local_0b6bce05) | done | landed; worktree sharp-roentgen-34aa07 clean |
| #768 Task B: trusted-source rules (local_8a8fda71) | done; sub-coordinator closed | landed; worktree focused-dhawan-01f71d clean |
| ↳ Fix failed email/Teams reads (local_b6ade54a) | done | landed; worktree agitated-jang-1e9db5 holds uncommitted diffs it says are not its own. Do not remove without cleanup-worktree audit |
| ↳ Load all ClickUp history (local_48ba7423) | done; proof page carried as Task 4 | landed; worktree busy-swirles-fb3888 clean |
| ↳ ClickUp paths fork (local_300236a6) | done | claude/serene-sinoussi-4fd840 clean |
| ↳ Wider mailboxes (local_fdc74742) | done | landed; worktree elastic-lewin-7ad22d clean |
| ↳↳ Background batch pricing (local_44f0096c) | done; proof carried as Task 6 | landed; worktree trusting-jackson-ffc2f0 clean |
| #768 Task C: item journey (local_fbcde110) | done; chart citation carried as Task 2 | landed; worktree beautiful-shirley-8bfbad clean |
| ↳ DesignFlow read access (local_3b431d60) | done, no open tasks | landed |
| Coordinator (this) | closed | claude/theoracle-coordinator-4ff7a0 (this handoff only) |

No session holds a shared-db claim or the release slot. The coordinator's `ai-shared-db-closeout-check` returned `ok:true` at 2:20 PM EST 2026-12-06.

## Child handoffs

- https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-06T1925Z-edge-dev3-claude-768-process-chart-reading.md (Task 2)
- https://github.com/u2giants/theoracle/blob/3dd8286ef87d7afc3c74b9d6927dee8c4a9ec99b/HANDOFF.d/2026-12-06T1925Z-edge-dev3-claude-768-new-test-questions.md (Task 5)
- https://github.com/u2giants/theoracle/blob/3dd8286ef87d7afc3c74b9d6927dee8c4a9ec99b/HANDOFF.d/2026-12-06T1925Z-ahazan-claude-haiku-batch-proof.md (Task 6)

## Sub-agent blocks (shared-database work)

### Agent: Task 1, Oracle reader row access (popcre/shared-db)
Asked to give `oracle_directory_reader` row-level read on seven order tables. It renumbered migration version to 20261225160300 after a backdated-version rejection and fixed a milestone-table test. PR 7396 merged 2026-12-02 2:46 PM EST and was promoted. PR 7421 recorded the milestone-defunct ruling. Issue #7378 is closed. Its worktree is finished. It deliberately did nothing on the milestone table (defunct).

### Agent: DesignFlow read access (popcre/shared-db 7423)
Asked to let Oracle read DesignFlow design and licensing records. It fixed a policy-count test failure. PR 7423 merged 2026-12-02 11:41 PM EST and was promoted. Claim #7422 is closed. Its worktree is finished.
