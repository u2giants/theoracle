---
issue: 768
status: OPEN
owner: antigravity/35d177db (coordinator session on edge-dev)
---

# HANDOFF — close-nested: Oracle coordinator tree of 2026-12-10 (edge-dev, Antigravity)

Written about 6:53 PM EST 2026-12-10 by the Antigravity coordinator session on `edge-dev`. It executed all runnable tasks (Tasks 1, 2, 3, and 6) from the previous coordinator handoff ([`2026-12-10T0700Z-edge-dev4-claude-close-nested-oracle-coordinator-2.md`](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T0700Z-edge-dev4-claude-close-nested-oracle-coordinator-2.md), retired in this PR under the successor rule; all unverified/open items are carried forward below). Each child handoff linked in `## Child handoffs` remains authoritative for its own details — read the relevant one before starting a task.

Tracking issue: https://github.com/u2giants/theoracle/issues/768

## 0. ⚠️ BUSINESS DECISIONS ONLY THE OWNER CAN MAKE

Put **all** of these to Albert in ONE message before starting work. Each has a recommendation.

**Blocking:**

1. **Refill direct OpenAI API credits?** During Task 3's 1-hour live watch (5:43–6:44 PM EST 2026-12-10), `2,756` retried message-relations chunks failed with `provider openai returned HTTP 429: You have no credits remaining` (see [`#768` comment 7604363598](https://github.com/u2giants/theoracle/issues/768#issuecomment-7604363598)). Because both `relations_messages` and `vision` are seated on `openai/gpt-6-luna`, exhausted OpenAI credits stop email/Teams linking (holding unread at `8.81%` overall / `7.29%` non-retracted and blocking Open tasks 1 and 2) and also affect ClickUp image reading. *Recommendation: refill direct OpenAI API credits rather than changing the qualified model seat without a blind test.*

**A wrong guess is recoverable:**

2. **Keep ClickUp image reading on Luna with a daily spend cap?** On 2026-12-10 at 1:26 PM EST, vision moved off Sonnet 5.5 to `openai/gpt-6-luna` ([`#768` comment 7596207244](https://github.com/u2giants/theoracle/issues/768#issuecomment-7596207244)); workflow diagrams moved to Haiku 5.5 medium ([`#1260`](https://github.com/u2giants/theoracle/pull/1260), [`#1266`](https://github.com/u2giants/theoracle/pull/1266)), routine ClickUp design assets are filtered ([`#1268`](https://github.com/u2giants/theoracle/pull/1268)), and the brain crash fix ([`#1241`](https://github.com/u2giants/theoracle/pull/1241)) is proven live ([`#1278`](https://github.com/u2giants/theoracle/pull/1278)). *Recommendation: keep ClickUp image reading on with a daily spend cap once OpenAI credits are refilled.*
3. **Does another app share Oracle's old Anthropic key?** About `$5.30` of Sonnet batch spend on 2026-12-09 (2:30–5:00 PM EST) could not be traced to Oracle ([`#768` comment 7567828379](https://github.com/u2giants/theoracle/issues/768#issuecomment-7567828379)). Note Oracle's own `ANTHROPIC_API_KEY` was moved to its own Oracle-scoped 1Password field on 2026-12-09 ([`#1252`](https://github.com/u2giants/theoracle/pull/1252)). *Recommendation: if another app used the old key, give that app its own key.*

**Waiting on someone else (not a question):**

- Jessica is drawing a new core-process chart to replace `"Pop_Creations_Flow"` (Albert, 2026-12-09). Open task 4 waits on it.

**Already settled — do NOT re-ask:**

- The current licensing approver stays as is for now (Albert, 2026-12-09: "maybe in the future, but for now, leave [the current approver]").
- The `$5` per-run intake cap is approved and live, counting sorting spend (Albert, 2026-12-09; `#1162`, `#1230`).
- SubQ feedback has already been sent by Albert (2026-12-09; `#1161`).
- Vision must not run on Sonnet 5.5 (too expensive) — seated on `openai/gpt-6-luna` (Albert, 2026-12-10 1:26 PM EST; [`#768` comment 7596207244](https://github.com/u2giants/theoracle/issues/768#issuecomment-7596207244)).
- Haiku 5.5 medium selected for workflow diagrams ([`#1260`](https://github.com/u2giants/theoracle/pull/1260), [`#1266`](https://github.com/u2giants/theoracle/pull/1266)).
- Provider retention ruling: use authorized providers/endpoints; zero data retention is not an owner requirement (Albert, 2026-12-10; [`#1245`](https://github.com/u2giants/theoracle/pull/1245)).
- Quality-before-price standing rule (Albert, 2026-12-08 3:21 PM EST); Relace for fact-pulling; "keep going overnight".

## 1. What this application is

Oracle (https://github.com/u2giants/theoracle) is POP Creations' company brain. It ingests email, Microsoft Teams chats, ClickUp tasks/docs/attachments, DesignFlow (PLM) records, and ERP order history; extracts entities, relations, and authority/decision rules into Postgres (Supabase) and a FalkorDB graph; and answers employee questions with verbatim citations via `apps/web` (Next.js on Vercel, including `/map/eval`) and `apps/brain` (Python service on Coolify app `uge6pfm4qapktivto4981mtg` at `https://oracle-brain.designflow.app`, health `/health` returning `{"ok":true,"db":true,"graph":true}`).

**Release protocol:** one release at a time. Claim the slot with a signed comment on `#768`, drain the brain (`POST /worker/drain`), wait for running jobs (deploy over relations-only jobs only per prior ruling; orphan sweep recovers them), pin the immutable GHCR `BRAIN_IMAGE_TAG`, deploy, verify `/health` and Coolify `running:healthy`, undrain, then post `Released <short-sha>` on `#768`.

## 2. What this session tree set out to do

Coordinate and verify the open tasks from `2026-12-10T0700Z-edge-dev4-claude-close-nested-oracle-coordinator-2.md` without doing task work in the coordinator, respecting dependencies, time gates, and the single-writer `#768` release protocol.

## 3. Current state (verified 6:53 PM EST 2026-12-10)

- **Brain health & runtime:** `/health` returns `{"ok":true,"db":true,"graph":true}` (verified 6:52 PM EST). Live Coolify image is `c2ca7df3f55342c2be1e207e4a3d9cd8c3612de2` (`#1285` + `#1287`), `BRAIN_RELATIONS_WORKERS=12`, `BRAIN_DB_POOL_SIZE=13`, `draining: false`. The `#768` release slot is **free**.
- **Code merged on `main` not yet released:** PR [`#1300`](https://github.com/u2giants/theoracle/pull/1300) (`06cf78e3a4d17671ec23aedea6db4ff5815c9112`, abort `_run_message_batch` on `_is_billing_error` instead of marking chunks failed) and concurrent PRs on `main` (`#1292`, `#1293`, `#1298`, etc.) await the next scheduled release.
- **Email/Teams unread:** `2,703 / 30,690 (8.81%)` overall (`2,030 / 27,838 = 7.29%` non-retracted) as of 6:44 PM EST ([`#768` comment 7604363598](https://github.com/u2giants/theoracle/issues/768#issuecomment-7604363598)). Blocked from clearing `< 2%` only by exhausted direct OpenAI API credits (`HTTP 429: You have no credits remaining`).
- **All active subagents:** closed/cleaned up except the paused browser subagent (`BLOCKED / AUTH_REQUIRED` because the Antigravity browser pane on `edge-dev` was signed out of GitHub).

## Landed and verified

- **Task 1 — Brain crashes:** Confirmed host OOM kill during concurrent ClickUp attachment recovery (`#1241` bounded to 2 in flight, live in `5f19eb79` / `b20b6ec3`), verified 3h 28m crash-free uptime under ClickUp attachment load (`https://github.com/u2giants/theoracle/issues/768#issuecomment-7601861899`), and retired `HANDOFF.d/2026-12-10T0538Z-edge-dev4-claude-768-brain-crashes.md` via PR [`#1278`](https://github.com/u2giants/theoracle/pull/1278) (`f6de8b7e3073be2d59f446a8953eb3c0d0ea2421`).
- **Task 2 — 24-hour collection PASS:** Verified `clean = true` (`delta_done: 41 >= 40`, `failed: 0`, `stuck: 0`, `silent_stalls: 0`) at 4:57 PM EST (`https://github.com/u2giants/theoracle/issues/768#issuecomment-7601849951`) and retired `HANDOFF.d/2026-12-10T0251Z-edge-dev4-claude-768-collection-cadence.md` via PR [`#1279`](https://github.com/u2giants/theoracle/pull/1279) (`b55b061b35124a9ff54837b250ae982756c3cc78`).
- **Task 6 — DesignFlow licensing sync scheduling:** Dedicated `brain-main-scheduler` daemon thread + drain recheck shipped in PR [`#1280`](https://github.com/u2giants/theoracle/pull/1280) (`889ddc1e7302fed6e5188ecd81b58d53f6b0395d`) and PR [`#1284`](https://github.com/u2giants/theoracle/pull/1284) (`0aab5f09b59b26f316f834dd13cb2bc479c0f9ff`, closes `#1281`), released live at 5:29 PM EST (`https://github.com/u2giants/theoracle/issues/768#issuecomment-7602609675`), live chunk tagging confirmed (`3,035 / 3,035` `designflow_licensing` chunks tagged, `https://github.com/u2giants/theoracle/issues/768#issuecomment-7602678721`), and `HANDOFF.d/2026-12-09T2241Z-edge-dev4-claude-768-licensing-sync-scheduling.md` retired via PR [`#1290`](https://github.com/u2giants/theoracle/pull/1290) (`1c0a6a93562ba7821618cdcdd364345851f53251`).
- **Task 3 — Raise relations workers 8 → 12 (+ scoped retry & billing-error fix):** Shipped scoped resumable retry route `POST /jobs/retry-partial-extractions` in PR [`#1285`](https://github.com/u2giants/theoracle/pull/1285) (`1691b6651e2548d3aaa801ac737136398c803efa`) + review-fixer PR [`#1287`](https://github.com/u2giants/theoracle/pull/1287) (`c2ca7df3f55342c2be1e207e4a3d9cd8c3612de2`, closes `#1286`), released live with `BRAIN_RELATIONS_WORKERS=12` and `BRAIN_DB_POOL_SIZE=13` at 5:43 PM EST (`https://github.com/u2giants/theoracle/issues/768#issuecomment-7602961498`), passed 1h 1m crash-free live watch (`1,892` `relations` jobs `done`, avg `38.1s`, max `85.3s`, `0` > 20m, `0` restarts, `https://github.com/u2giants/theoracle/issues/768#issuecomment-7604363598`), fixed `_run_message_batch` billing-error propagation in PR [`#1300`](https://github.com/u2giants/theoracle/pull/1300) (`06cf78e3a4d17671ec23aedea6db4ff5815c9112`), and updated docs in PR [`#1303`](https://github.com/u2giants/theoracle/pull/1303) (`3d53b8b5861700c779559c28a27e3fff0b9c0dc8`).

## 4. Everything we tried that did NOT work

- **Using existing `POST /jobs/retry-failed` to clear the `8.80%` email/Teams backlog:** Rejected after read-only inspection of [`apps/brain/brain/api/sources.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/api/sources.py#L880-L941) showed it is unscoped (would requeue `~14,000+` failed jobs globally, including `12,811` ClickUp `read_source` jobs) and misses `2,451` of the `2,452` `partial` sources (which had no failed `cmap.job` row).
- **Using `POST /sources/{id}/reread`:** Rejected because `read/pipeline.py` deletes existing `cmap.chunk` rows and re-runs full reading and already-completed `flat` extractions.
- **Re-running `POST /jobs/retry-partial-extractions` before checking OpenAI credits:** Queuing `1,990` non-retracted email/Teams sources (`141` `classify_extract` + `1,849` `relations`) proved 12-worker throughput (`1,892/hr`), but left unread flat at `8.81%` (`7.29%` non-retracted) because `provider openai returned HTTP 429: You have no credits remaining` failed `2,756` chunks. Do not re-run `retry-partial-extractions` until OpenAI credits are verified live.
- **Clearing `#768` comment `7566550829` edit history in Antigravity browser on `edge-dev`:** GitHub was signed out in the browser pane (`BLOCKED / AUTH_REQUIRED`), and GraphQL `userContentEdits` confirms no API exists to delete a revision.
- **Running Task 4 (`Submit the 21 test questions`) from `edge-dev`:** Private question drafts live only on `edge-dev4` and must never be committed to GitHub.
- **Inherited lessons kept from prior tree:** Never deploy over a claimed `#768` slot; deploy over relations-only jobs when needed (orphan sweep recovers them); keep `BRAIN_DB_POOL_SIZE <= 13` (Supabase session pooler limit 15); 1Password lookup requires vault UUID rather than name on some hosts.

## 5. Root causes and key findings

- **Why `2,451` `partial` email/Teams sources never auto-retried:** When ≥ 1 chunk succeeds and another fails, `finish_source()` marks `read_state = 'partial'` while `cmap.job` marks the job `done`. Scoped `POST /jobs/retry-partial-extractions` ([`apps/brain/brain/api/sources.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/api/sources.py)) targets `read_state IN ('partial', 'failed')` with `cmap.extraction.error IS NOT NULL`, skips soft-retracted and active-job sources (`#1287`), and queues only `classify_extract` (if any `flat` failure) or `relations` (preserving completed chunks).
- **Why `_run_message_batch` left sources `partial` on OpenAI billing 429s:** Unlike `sync_pending` ([`apps/brain/brain/extract/relations.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/extract/relations.py#L2045)), `_run_message_batch` caught exceptions after batch fallback and called `record_chunk_failure` without checking `_is_billing_error(exc)`. Fixed in PR [`#1300`](https://github.com/u2giants/theoracle/pull/1300) (merged, awaiting next release).
- **Unread floor once OpenAI credits are refilled:** Only `39` of `30,690` email/Teams sources (`0.13%`) are empty-transcript `read_source` failures; clearing the `~1,990` non-retracted extraction-error sources will drop unread well below Task 4's `2%` gate.

## 6. Open tasks (one nested session each; order = priority, dependencies marked)

Start every task fresh from `main` of `u2giants/theoracle` unless noted.

1. **Clear email/Teams unread below 2% after OpenAI credits refill.** **after:** §0 item 1 (Albert confirms OpenAI API credits refilled). First verify a direct OpenAI call succeeds (no `429: You have no credits remaining`). Then release the latest green `main` Brain image carrying `#1300` (`06cf78e3` or newer descendant) through the `#768` release slot while keeping `BRAIN_RELATIONS_WORKERS=12` and `BRAIN_DB_POOL_SIZE=13`. Next call `POST /jobs/retry-partial-extractions` with `{"origins": ["email", "teams_chat"], "dry_run": true}` to confirm counts, then `dry_run: false`, and monitor until email/Teams unread (`origin IN ('email','teams_chat')`) drops below `2%`. *Done when* unread is `< 2%` (both overall or non-retracted clearly reported), counts are posted signed on `#768`, and `/health` returns `{"ok":true,"db":true,"graph":true}`. Resume from `main`; needs `#768` release slot. Issue: https://github.com/u2giants/theoracle/issues/768.
2. **Submit the 21 test questions.** **after:** Open task 1 (`< 2%` unread). Follow https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T0655Z-edge-dev4-claude-768-test-questions-ready-to-submit.md. **Must run on `edge-dev4`**, because the private question drafts live only there and must never go on GitHub. When email/Teams unread is under `2%`, run the submit script, export and delete the old 45 through admin routes, and retire `2026-12-10T0655Z-edge-dev4-claude-768-test-questions-ready-to-submit.md` plus its two predecessor files (`2026-12-08T2210Z` and `2026-12-06T1955Z`) in one PR. *Done when* 21 are live on `/map/eval`, 0 old remain live, counts are posted signed on `#768`, handoffs are retired, and Albert is told the approver note can go out. Issue: https://github.com/u2giants/theoracle/issues/768.
3. **Eval recall scoring and Haiku batch note.** **after:** Open task 2, plus at least 1 question approved by a department approver. Follow https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T0650Z-edge-dev4-claude-768-eval-recall-and-haiku-batch.md. *Done when* signed counts are posted on `#546` (https://github.com/u2giants/theoracle/issues/546), the counts-only batch note PR is merged, and that handoff is retired. Issue: https://github.com/u2giants/theoracle/issues/546.
4. **Chart citation in the audit answer.** **after:** Jessica's new core-process chart reaches Oracle (§0). Details: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-06T1925Z-edge-dev3-claude-768-process-chart-reading.md and https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-08T2207Z-edge-dev4-claude-768-job8-reading.md. *Done when* the PPS audit answer cites the new chart, posted signed on `#768`, and those handoffs are retired. Issue: https://github.com/u2giants/theoracle/issues/768.
5. **SubQ free-week rule removal.** Time-gated: **after Sun 2026-12-13 11:59 PM EST**. Follow https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-08T1835Z-edge-dev4-claude-subq-free-week-expiry.md. *Done when* the free-week rule is removed per the handoff, PR merged, and that handoff retired. Issue: https://github.com/u2giants/theoracle/issues/768.
6. **Clear a staff name from `#768` comment edit history.** No code dependencies; **needs a browser session signed in to GitHub as `u2giants`**. On https://github.com/u2giants/theoracle/issues/768#issuecomment-7566550829 (GraphQL node `IC_kwDOSijaj88AAAABwwBnLQ`, currently 2 non-deleted edits `2026-12-09T21:34:26Z` and `2026-12-10T06:48:29Z`), open GitHub's web "edited" dropdown menu and click "Delete revision" on the `2026-12-09` revision (there is no API for this). *Done when* GraphQL `userContentEdits` confirms the `2026-12-09` revision has `deletedAt != null` and the history no longer shows the name. Issue: https://github.com/u2giants/theoracle/issues/768.

**Also open, owned outside this tree (check, don't duplicate):**
- Answer quality (round 2): https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T2240Z-edge-dev4-claude-close-nested-768-answer-quality.md and https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T1746Z-edge-dev4-claude-768-answer-quality-round2.md
- Flat classification drain: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T2209Z-edge-dev4-codex-flat-classification-drain.md
- Function assign release & proof: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T2259Z-edge-dev4-codex-function-assign-release-proof.md
- Role follow-ups: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T2205Z-edge-dev4-claude-close-nested-768-role-followups.md
- ClickUp read recovery: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T1715Z-edge-dev4-codex-clickup-read-recovery.md
- Retrieval drops sources: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-09T2239Z-edge-dev4-claude-retrieval-drops-sources.md

## Child handoffs (authoritative details — do not edit)

- Test questions: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T0655Z-edge-dev4-claude-768-test-questions-ready-to-submit.md
- Eval recall + Haiku batch: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T0650Z-edge-dev4-claude-768-eval-recall-and-haiku-batch.md
- Chart citation: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-06T1925Z-edge-dev3-claude-768-process-chart-reading.md and https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-08T2207Z-edge-dev4-claude-768-job8-reading.md
- SubQ expiry: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-08T1835Z-edge-dev4-claude-subq-free-week-expiry.md

## Tree closed (Part b — per-subagent summaries)

| Subagent Role | Final state | Shipped / Proof | Branch / Worktree |
|---|---|---|---|
| Brain Crash Verifier (`c0f0a9d8`) | closed; verified done | `#1278`, `#768` comment `7601861899` | branch deleted; subagent killed |
| Collection Cadence Checker (`42a11f0b`) | closed; verified done | `#1279`, `#768` comment `7601849951` | branch deleted; subagent killed |
| Licensing Sync Engineer (`136e223b`) | closed; verified done | `#1280`, `#1284`, `#1290`, `#768` comment `7602678721` | branch deleted; subagent killed |
| Relations Worker Scaler (`8cf44a9a`) | closed; verified done (flagged OpenAI 429 blocker) | `#1285`, `#1287`, `#1300`, `#1303`, `#768` comment `7604363598` | branch deleted; subagent killed |
| GitHub Revision Cleaner (`7ef0271c`) | idle (`BLOCKED / AUTH_REQUIRED`) | no edits (browser signed out) | no branch/worktree; carried forward as Open task 6 |

- **Brain Crash Verifier (`c0f0a9d8`):** Asked to prove crash root cause and 2+ hours crash-free under ClickUp attachment load. Verified host OOM confirmation (`#1241`), 3h 28m crash-free uptime on `b20b6ec3` (336 `read_source`, 574 `relations`, 0 restarts), posted proof on `#768`, retired `2026-12-10T0538Z-edge-dev4-claude-768-brain-crashes.md` (`#1278`), and wrapped up cleanly. Did not claim the release slot (no code edit needed).
- **Collection Cadence Checker (`42a11f0b`):** Asked to run the post-11:41 AM EST 24-hour collection check and measure email/Teams unread %. Verified `clean = true` (`41 >= 40` deltas, `0` failed/stuck), measured `8.80%` unread, posted `#768` comment `7601849951`, retired `2026-12-10T0251Z-edge-dev4-claude-768-collection-cadence.md` (`#1279`), and wrapped up cleanly.
- **Licensing Sync Engineer (`136e223b`):** Asked to allow scheduled main-lane checks while main lane is busy, test, release, and prove live >0 licensing chunks tagged. Shipped `#1280` + `#1284` (`is_draining()` recheck), released `0aab5f09` via `#768` slot (`7602609675`), verified `3,035 / 3,035` chunks tagged (`7602678721`), retired `2026-12-09T2241Z-edge-dev4-claude-768-licensing-sync-scheduling.md` (`#1290`), and wrapped up cleanly. Kept `BRAIN_RELATIONS_WORKERS=8` untouched per coordinator instruction.
- **Relations Worker Scaler (`8cf44a9a`):** Asked to scale `BRAIN_RELATIONS_WORKERS` 8 → 12 and watch 1 hour. Discovered `relations` queue at `0` with `2,659` `partial`/`failed` extraction sources; shipped scoped `POST /jobs/retry-partial-extractions` (`#1285`, fixed in `#1287`), released `c2ca7df3` with `BRAIN_RELATIONS_WORKERS=12` (`BRAIN_DB_POOL_SIZE=13`), ran `retry-partial-extractions` (`1,990` queued), proved 1h crash-free at `1,892` jobs/hr (`7604363598`), surfaced live OpenAI credit exhaustion (`HTTP 429`), fixed `_run_message_batch` billing-error propagation (`#1300`), updated [`docs/configuration.md`](https://github.com/u2giants/theoracle/blob/main/docs/configuration.md) (`#1303`), and wrapped up cleanly. Deliberately did not swap `relations_messages` off `openai/gpt-6-luna` or re-run `retry-partial-extractions` pending owner OpenAI refill.
- **GitHub Revision Cleaner (`7ef0271c`):** Asked to delete the `2026-12-09` edit revision of `#768` comment `7566550829`. Found GitHub signed out in browser and paused cleanly at `BLOCKED / AUTH_REQUIRED` without modifying anything.

## 7. Constraints and gotchas

- One release at a time, claimed on `#768`. Never deploy without a claim.
- Verify every child's report against GitHub and `https://oracle-brain.designflow.app/health`.
- Quality-before-price standing rule for any model change (blind test required).
- Never put test-question drafts, email text, or staff names on GitHub (public repository).
- Quote all human-facing times in EST (`America/New_York`). On Windows Git Bash, verify system timezone offset (`UTC-5` in EST).
- Any child idle 30 minutes without progress: nudge, then re-route.

## 8. Access and environment

- `gh` is authenticated as `u2giants`; Supabase read-only queries run via Supabase MCP / `op run` session pooler; Coolify is reached via Coolify API per [`docs/agents/12-credentials-and-environment.md`](https://github.com/u2giants/theoracle/blob/main/docs/agents/12-credentials-and-environment.md).
- Secrets live in 1Password vault `vibe_coding` (including `BRAIN_SHARED_TOKEN` item `4lm6bpl7bc25lqne4meumwcd2a` and Oracle's scoped `ANTHROPIC_API_KEY`); never print secret values.
- Private test-question drafts for Open task 2 exist **only on `edge-dev4`**.

## 9. Open questions and risks

- Direct OpenAI API credits are at zero (`HTTP 429: You have no credits remaining`), halting `relations_messages` (`openai/gpt-6-luna`) and impacting `vision` (`openai/gpt-6-luna`).
- PR [`#1300`](https://github.com/u2giants/theoracle/pull/1300) is merged on `main` (`06cf78e3`) but not yet deployed on Coolify; bundle it into Open task 1's release once OpenAI credits are refilled.
- External workstreams (`answer-quality`, `flat-classification-drain`, `function-assign`, `clickup-read-recovery`) are also active on `u2giants/theoracle` — check `#768` before claiming the release slot.
