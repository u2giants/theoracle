---
issue: 768
status: OPEN
repo: u2giants/theoracle
---

# Oracle #768: fix the leftover failed reads, make Oracle cite the process-chart reading, rerun the 24-hour collection check, write the ClickUp proof

Consolidated 2026-12-06 (about 2:55 PM EST) from five edge-dev3 handoffs while that machine is being replaced by Windows 11. Self-contained; no chat context assumed.

## 0. Owner decisions (Albert only)

- Nothing blocks this work. Do NOT add technical approvals.
- Open, owner-only, do nothing until he answers: whether Oracle should name the former staff behind about 65,600 ClickUp steps (ClickUp reports them only as deactivated accounts; needs a past-employee list with ClickUp emails). Asked 2026-12-04 8:41 PM EST, no answer.
- Settled, do not re-ask:
  - 2026-12-03 Albert kept the OpenAI discount (batch) route for the reading step instead of paying about double for speed. Do not switch it. (A separate handoff, relations-routing, covers #993, which moves relations back to batch.)
  - 2026-12-02 8:26 PM EST Albert: production-milestone data is defunct (done natively in DesignFlow). The milestone table stays empty by design.
  - Never change the OpenRouter guardrail (it blocks GLM 5.4; leave it).
  - ClickUp capture 96.15% complete was accepted as final by Albert 2026-12-04 3:41 PM EST.

## 1. Goal

Oracle (repo https://github.com/u2giants/theoracle, brain on Coolify https://oracle-brain.designflow.app, web https://oracle.designflow.app) must read all incoming email, Teams and ClickUp reliably, cite the verified reading of the core process chart, and have a passing 24-hour clean-collection check. Tracking issue: https://github.com/u2giants/theoracle/issues/768. Read https://github.com/u2giants/theoracle/blob/main/AGENTS.md first.

## 2. Done-when

1. Leftover failed + partial reads in `cmap.source` are under about 3% per origin (email, teams_chat); counts posted on #768.
2. A live `/answer` on "What happens after the PPS audit fails, and who reviews the audit?" cites source `ab2351ec-d12e-44c1-ba0d-3c6c7e75ba8c`, names the audit reviewer's role/person, and describes the Re-sampling loop back to the PPS Audit.
3. A signed PASS comment on #768 for a full 24-hour clean-collection window.
4. ClickUp counts-only proof page merged under `docs/verification/`, a #768 comment links it, and a plain-words path summary is given to Albert.

## 3. Verified state (checked 2026-12-06 2:55 PM EST)

- #768 is OPEN (last update 2026-12-05). #992 and #993 OPEN. The coordinator handoff PR https://github.com/u2giants/theoracle/pull/1001 and the child-handoff PRs #994 to #999 are merged; no newer work has started.
- Reading backlog cleared (2:19 PM EST): 1 email extracting, 0 relations queued or running. Leftovers at 2:20 PM EST in `cmap.source`: email failed 577, partial 1,351; teams_chat failed 51, partial 43. Never grouped by cause.
- Reading-speed PRs landed: #890, #896, #910, #911, #912, #914, #928, plus 8 sorting workers (set 2026-12-03). Retry-failed dedupe landed (#876, #881, #886): the app's own retry path is safe; never hand-insert jobs.
- Process chart: source `b74375da-4232-45f9-83d7-beb9bd5bc7b0` (the chart). Gemini 4 Hydrogen's verified full reading (71 of 71 arrows correct) was uploaded as source `ab2351ec-d12e-44c1-ba0d-3c6c7e75ba8c` (kind text, role observed_practice, effective 2025-12-11). All four of its jobs are done but `read_state` is `partial`, and a live /answer at 2:22 PM EST did not cite it. (According to the chart: Gina reviews the audit; a failed audit goes to Re-sampling at the factory then loops to PPS Audit.) Seven models scored 71/71: Claude Sonnet 5.5, Opus 5.5, Fable 5.2, GPT 6.2 Astra, GPT 6.2 Sol, Gemini 4 Hydrogen, Gemini 4 Neon.
- Collection check: FAILED at the 2026-12-03 12:05 AM EST run (delta_done 25 of 40; 1 stuck backfill; 12 of 39 ClickUp partitions about 122 minutes behind): https://github.com/u2giants/theoracle/issues/768#issuecomment-7368372468 . Query and pass rules: https://github.com/u2giants/theoracle/issues/768#issuecomment-7335849175 . Not rerun since. Since then the ClickUp webhook and history load (PRs #897, #906) and reader changes shipped.
- ClickUp: status history loaded for 13,278 of 13,303 tasks; webhook registered. Capture of full activity history: 22,544 tasks attempted, 21,677 complete (96.15%), 867 incomplete with reasons. Flow layer `cmap.process_event` (origin clickup): 115,254 events, 22,563 tasks, 34,551 with a verified person (20 people). Code: https://github.com/u2giants/theoracle/pull/973 and https://github.com/u2giants/theoracle/pull/982 (deployed). Proof page: https://github.com/u2giants/theoracle/pull/954 ; signed counts https://github.com/u2giants/theoracle/issues/768#issuecomment-7425438558 .
- Actor labels: 94 distinct; 23 mapped, 5 partial, 66 never (26 automations, 5 ambiguous, rest deactivated accounts).

## 4. Remaining steps, in order

1. **Leftover failed/partial reads.** Group failed and partial `cmap.source` rows by origin and error cause (counts only). Find the root cause in the brain reader code, fix by PR from a fresh branch off `main` in its own worktree, release (see section 6), then re-read through the app's own retry route.
2. **Process-chart citation** (may share a cause with step 1; run after step 1 merges or coordinate files). Check `read_notes` and `read_error` on source `ab2351ec` and the chunk count in `cmap.chunk` (28 on 2026-12-03). Check whether the chunks have embeddings and whether the answer path filters on `read_state` or `source_role`. Fix in code by PR; do not hand-edit rows. Ask the PPS question again and confirm done-when 2.
3. **24-hour collection check.** Run the query now for the last 24 hours. PASS: post a signed PASS. FAIL: find why deltas finish at about half the 30-minute rate, clear any stuck job, fix the ClickUp lag by PR, release, restart the 24-hour window from the release. Run after step 1 to avoid release-slot contention.
4. **ClickUp proof page and path map.** (a) Counts-only proof under `docs/verification/`: Oracle's 13,303 task headers vs ClickUp's 13,299 unique tasks, read % from `cmap.source` origin `clickup` (needs 98% or more; check `read_state` counts first), path event counts by kind. (b) Summarise common status paths and side routes per list/space from `cmap.clickup_task_event` (kinds history and webhook), counts only; deliver to Albert in plain words.
5. **Parked ClickUp items.** (a) Former-staff naming: only if Albert supplies a past-employee list, map those accounts to person entities through the same verified-email path used in PR #982, rerun the projection through the service-token admin route, report before/after counts on #768. (b) Production email sign-in returns HTTP 500: https://github.com/u2giants/theoracle/issues/981 (unowned, OPEN).

Every task: fresh branch off `main`, own worktree, PR, prove done-when live, post counts-only signed evidence on #768, then run wrap-up.

## 5. Traps and learnings

- Never add a wait, retry delay or timeout longer than 30 minutes. OpenAI batches may take up to a day; read counts drop in steps, so a flat count is not proof of a stall.
- Two sorting (classify) workers could not keep up with new mailboxes (backlog 1,545 to 2,377 in 30 minutes); 8 fixed it.
- Child reports with wrong times: compute times from `TZ=America/New_York date` and verify against the live service. Idle sessions are not woken by anything; run a bounded background wait (30 minutes or less) yourself.
- The shared-db close-out check once falsely reported a malformed claim (https://github.com/popcre/ai-devops/issues/3099, closed); it ran clean 2026-12-06.
- Hand-written loops over `gh pr view` are blocked by the pr-poll-guard hook; use one `gh pr list --json` query or `bin/ai-pr-wait <pr>`.
- ClickUp history: ClickUp Enterprise audit endpoint is not available; Claude's own Chrome scripting in ClickUp was blocked by the safety classifier; 98% completeness was not reachable (354 incomplete tasks lack a creation record). The capture ledger and Chrome profile used for the import lived on edge-dev3 only; the import is finished, so do not try to resume it.
- Public repo: counts only; never paste email or chat text, names tied to records, or approver names.
- Reply style for Albert: at most 120 words, plain words, a Still open block, times in EST.
- One brain release at a time through the #768 release slot ("taking the release slot", drain, deploy, health, undrain, "released"; docs/deployment.md, section "Brain service"). A child whose background watch dies can hold the slot for hours; check it when releases stall.
- Production is read-only by default. Supabase MCP `supabase-oracle` reads only; writes via psql through the 1Password `op_run` tool with `op://` references (item for the Oracle session pooler; the direct DB host is IPv6-only and unreachable from some machines).

## 6. Access and environment

- GitHub as `u2giants`. Secrets only in 1Password vault `vibe_coding` via `op_run` with references; never print values.
- Brain health: https://oracle-brain.designflow.app/health. Brain admin calls need the `x-brain-token` header plus an `x-user-id` of an active admin.
- Release procedure: https://github.com/u2giants/theoracle/blob/main/docs/deployment.md . Coolify API is reached over the tailnet from the hetz server (see the relations-routing handoff for details).

## 7. Source handoffs replaced

- 2026-12-06T1924Z-edge-dev3-claude-close-nested-768-front-half.md (Tasks 1 to 4 only; Tasks 5 to 8 are in the sibling handoff 768-test-questions-and-proofs)
- 2026-12-06T1925Z-edge-dev3-claude-768-process-chart-reading.md
- 2026-12-06T1920Z-edge-dev3-claude-clickup-flow-768.md
- 2026-12-04T0136Z-edge-dev3-codex-clickup-activity-768.md (already deleted from `main`; its work completed)
- 2026-12-02T1705Z-edge-dev3-claude-close-nested-768-phase9.md (dead ends only; its Tasks 2 to 4 are PAUSED by the owner)
- 2026-12-02T0240Z-edge-dev3-claude-768-plan-review-revisions.md (traps only)

Keep on `main` until all steps are proven, then delete: the front-half handoff's section 4 and the phase-9 handoff's section 4 hold dead ends found nowhere else.

## 8. Windows notes

- Nothing in these steps needs Linux-only paths. `TZ=America/New_York date` does not work in Git Bash; use `[System.TimeZoneInfo]` in PowerShell or compute from UTC minus 5 (EST) / 4 (EDT).
- The model-reading test harness `~/.cache/flowimg` lived only on edge-dev3 and is lost; it is not needed.
- Local brain tests need a local Postgres (`DATABASE_URL`); on Windows run it in Docker Desktop or WSL.
- Run `bin/ai-pr-wait` from Git Bash, bash suites in Git Bash.

## Next-session prompt

```
Repo: u2giants/theoracle (Albert Hazan's Oracle company-brain project). Start in a fresh worktree off main; read AGENTS.md first.
Read this handoff from the repo's HANDOFF.d on GitHub, once merged: the file named *-edge-dev3-claude-768-reading-and-collection.md (ask for the path if not found; the older source handoffs it lists are also in HANDOFF.d).
Issue: https://github.com/u2giants/theoracle/issues/768
First: restate a short job plan, then re-measure the leftover failed/partial email and Teams reads in cmap.source (counts by origin and error cause), and start step 1 (root-cause the failures and fix by PR). Then follow the remaining steps in order. Never ask Albert to approve anything technical; his reply style is 120 words max, plain words, times in EST.
```
