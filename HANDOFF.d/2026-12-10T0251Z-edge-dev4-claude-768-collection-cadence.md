---
issue: 768
status: OPEN
owner: claude/agitated-northcutt-a7b054 (side session "24-hour collection check")
---

# HANDOFF — #768 job 8 part 3: 24-hour collection check and delta cadence (edge-dev4, Claude)

Written 9:51 PM EST 2026-12-09 by the Claude (Opus 5.5) side session that ran the #768 job 8 collection check, started by the "Theoracle nested session coordination" coordinator. Issue: https://github.com/u2giants/theoracle/issues/768

## 0. Business decisions only the owner can make

None. Nothing in this workstream needs Albert. The coordinator made the one technical choice on 2026-12-09: keep the bar at 40 deltas a day and fix the structure instead.

Already settled — do not re-ask:
- (2026-12-09, coordinator) The 40-deltas-a-day bar stays.

## 1. What this application is

Oracle (https://github.com/u2giants/theoracle) is POP Creations' company brain. It reads company email, Teams chats and ClickUp, builds a knowledge map, and answers staff questions. The brain service (`apps/brain`, Python/FastAPI plus a job worker) runs on Coolify at https://oracle-brain.designflow.app. Its database is Supabase Postgres (schema `cmap`).

"Delta collection" is the `intake_collect` job with `payload.mode = 'delta'`. Every ~30 minutes it pulls new messages for each active roster employee and advances a per-person watermark in `cmap.connector_state.cursor`.

## 2. What this session set out to do, and why

#768 job 8 part 3: run the read-only "24-hour collection check" SQL after 10:03 PM EST 2026-12-08 and post PASS/FAIL. The SQL is §4B of https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-08T2207Z-edge-dev4-claude-768-job8-reading.md (if that file has been retired, see git history). It failed, so the coordinator asked for the causes to be repaired.

PASS (`clean = true`) needs all of these in the last 24 h:
- ≥ 40 delta jobs done
- 0 failed and 0 stuck `intake_collect` jobs
- every roster partition has a watermark, and none lags > 2 h
- no connector `healthy`/`rate_limited` without a success in 2 h

## 3. Current state (9:51 PM EST 2026-12-09)

Check results:
- **First check, 10:03 PM EST 2026-12-08: FAIL** (20 deltas, 11 failed, 94 lagging, 1 silent). https://github.com/u2giants/theoracle/issues/768#issuecomment-7538862048
- **Re-check after #1129, 11:32 PM EST: deltas finishing, 0 lagging, 0 silent.** https://github.com/u2giants/theoracle/issues/768#issuecomment-7540426305
- **24-hour re-run, 9:20 PM EST 2026-12-09: FAIL, 18/40 deltas.** Every other condition was clean. https://github.com/u2giants/theoracle/issues/768#issuecomment-7572718835 (its cause-2 bullet was corrected at 9:23 PM EST)

Fixes:
- **#1129, merged and live:** a retraction lock timeout defers one partition instead of failing the whole delta. https://github.com/u2giants/theoracle/pull/1129, merge https://github.com/u2giants/theoracle/commit/4bb71a8368d792ffeefcdca61296d6c9f6f5ac2c, released in brain image `4bb71a83` at 11:32 PM EST 2026-12-08.
- **#1217, merged; release set for about 10:01 PM EST 2026-12-09:** the delta cadence runs start to start, and ClickUp content-recovery jobs go to the `intake_backfill` lane. https://github.com/u2giants/theoracle/pull/1217, merge https://github.com/u2giants/theoracle/commit/474ad9d7f83f95f9fbb3b7fd8c9be0d403ef91cc. All checks were green. The coordinator gave the release to the "768-stuck-jobs" session, which bundles it with #1220.

## 4. What did NOT work / wrong turns

- My first FAIL analysis on 12-09 said deltas were queued from the main lane's slow scheduling pass. Wrong: since #1008 (https://github.com/u2giants/theoracle/commit/ef98ed2c), the intake lane's own worker loop calls `maybe_queue_intake_collect` (https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/worker.py, search `intake_scheduler`). Don't "fix" that again.
- `ai-gh pr merge --auto` does not work in this repo: `allow_auto_merge` is false and there is no merge queue. Merge with `gh pr merge <n> --merge` once checks are acceptable.
- Brain tests on main had 7 pre-existing answer/eval failures on 12-08 (test_answer stall, 3 × test_authority_rules, 3 × test_eval_fixture). Under the lean-required-checks ruling they are advisory. #1217's run was fully green.

## 5. Root causes and findings

1. **Lock timeout (fixed by #1129).** `retract_intake_item` takes `pg_advisory_xact_lock(hashtext('cmap.intake_source_changes'))` (https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/retract.py). Long ingest or ClickUp-projection transactions hold that lock, and the delta's retraction hit the 2-minute role statement timeout. The exception escaped `run_collect`, so the whole job failed. Postgres logs showed 45 such timeouts in 24 h.
2. **11-hour drain (process, already fixed).** The 12:33 AM EST 2026-12-09 release script died before undraining. Every lane sat drained until 11:41 AM EST, and about 20 deltas were lost. https://github.com/u2giants/theoracle/blob/main/docs/deployment.md now warns that "a drain outlives the session".
3. **Cadence slack (fixed by #1217).**
   - The interval counted from the previous finish (`finished_at`), so start-to-start was ~34 min, at most ~42 a day against the bar of 40.
   - `/intake/clickup/content-recovery` put targeted and no-files passes on the `intake` lane, where a 25-minute pass held the delta back.
   - Fix: `created_at` cadence (https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/collect.py, `maybe_queue_intake_collect`); every content pass on `intake_backfill`, deduped by `payload.pass` = `targeted`/`full` (https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/api/intake.py, `queue_clickup_content_recovery`).
4. **Releases still cost deltas.** A release drains every lane, and drain-to-zero has taken up to 30 min (four releases on the evening of 12-09). Each one can skip a delta. Not fixed. Item in §9.

## 6. Exact next steps

1. **2-hour delta-gap proof: owned and run by this session itself, not handed off.** The combined release (#1220 + #1217) went live at about 10:01 PM EST 2026-12-09, and gaps are checked until 12:05 AM EST 2026-12-10. The result is posted on #768 as "delta-gap proof". If no such post exists, run this and post the gaps (≤ 35 min each = pass):
   ```sql
   select created_at, started_at, finished_at, state,
          started_at - lag(started_at) over (order by started_at) as gap
   from cmap.job where kind='intake_collect' and payload->>'mode'='delta'
     and created_at > '2026-12-10 03:01Z' order by created_at;
   ```
2. **Time-gated 24-hour PASS: run the §4B SQL after 11:41 AM EST 2026-12-10** (the coordinator's gate). If it fails only on `delta_done`, run it again after 10:05 PM EST 2026-12-10, when the whole window is on the new cadence. Post PASS/FAIL with counts on #768. *You'll know it worked when* `clean = true`. If it fails on `delta_done` only, count the release drains in the window (each costs ~1 delta) and report the number.
3. When step 2 PASSes, delete this file in a docs PR (successor rule), and tell the coordinator.

## 7. Constraints and gotchas

- Every human-facing time is EST. `TZ=America/New_York date` prints GMT on this Windows Git Bash, so convert by hand (UTC − 5).
- Releases go only through the #768 slot: post "Release slot claimed", drain to `running = 0`, pin `BRAIN_IMAGE_TAG`, deploy, check health, undrain, post "Released". Never run two releases in parallel. Whoever drains must confirm `"draining": false` before ending. Full procedure: https://github.com/u2giants/theoracle/blob/main/docs/deployment.md
- Sign every GitHub post. `$AI_GH_SIGNATURE` is empty on edge-dev4, so use `Posted by Claude chat (<session>) on edge-dev4`.
- Post counts only on #768: no names, addresses or message text.

## 8. Access and environment

- **Database:** the Supabase MCP `supabase-oracle` (`execute_sql`, `query_logs`) works for read-only SQL and the Postgres logs.
- **Secrets:** 1Password vault `vibe_coding` (id `pimcaogmxxzoafh7lsluj6uxkq`). Brain token: item `4lm6bpl7bc25lqne4meumwcd2a`, field `BRAIN_SHARED_TOKEN`. Coolify deploy token: item `u3aqw63jqnkmnziip3gp5hwb5m`, field `credential`; control plane `http://100.66.37.58:8000/api/v1`; app uuid `uge6pfm4qapktivto4981mtg`. Inject them only through `op_run` env.
- **GitHub:** `gh` is authenticated as `u2giants`.

## 9. Open questions and risks

- (2026-12-09) Each release drain can still drop a delta. Three or more releases in a 24-hour window, on top of normal jitter, could push the count under 40 even with #1217. If step 2 fails that way, the structural fix is to exempt the intake lane from the drain, or to resume it first. That is a technical choice for the coordinator, not Albert.
- (2026-12-09) Content-recovery jobs that were already queued on the `intake` lane before #1217 still run there once. Check `select count(*) from cmap.job where lane='intake' and payload->>'mode'<>'delta' and state in ('queued','running')`. It was 0 at 9:53 PM EST.
