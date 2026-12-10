---
issue: 768
status: OPEN
owner: claude session "768 unstick relations" (edge-dev4); crash work routed by the #768 coordinator session
---

# Handoff — Oracle brain keeps crashing (container restarts) while email/Teams linking catches up (#768)

Written 12:38 AM EST 2026-12-10 by Claude Code (Opus 5.5), session "768 unstick relations", machine edge-dev4.
This file replaces my earlier `HANDOFF.d/2026-12-10T0124Z-edge-dev4-claude-768-relations-throughput.md` (deleted in the same commit; its open items are carried forward in §3 and §6 below).

## 0. ⚠️ Business decisions only the owner can make

None — nothing in this workstream needs the owner. Every remaining step is technical and is done by the AI.

Already settled — do NOT re-ask:
- 2026-12-03 7:20 PM EST (#768): email/Teams relations keep the batch discount; OpenAI flex is billed at the batch rate (ruling 2026-12-08) and is the path in use.
- 2026-12-09 5:26 PM EST: the Anthropic key is in a "Haiku-only" workspace, so vision calls to Anthropic return HTTP 429 "0 requests per minute" on purpose. Leave those alone; they are not a crash cause.
- Coordinator ruling 2026-12-10 12:3x AM EST: keep `BRAIN_RELATIONS_WORKERS`=8 until the crash cause is fixed (do not raise to 12 yet).

## 1. What this application is

Oracle (repo https://github.com/u2giants/theoracle) is POP Creations' company-knowledge system. The **brain** (Python, https://github.com/u2giants/theoracle/tree/main/apps/brain) reads company email, Teams chats, ClickUp files and documents, extracts people/things/relations, and links them into a company map that answers staff questions.

- Runs as one Docker container on Coolify, app uuid `uge6pfm4qapktivto4981mtg`, public URL https://oracle-brain.designflow.app (health: `/health` → `{"ok":true,"db":true,"graph":true}`).
- Image: `ghcr.io/u2giants/theoracle-brain:${BRAIN_IMAGE_TAG}`, built by the GitHub Actions workflow "Brain image" on every main commit; `BRAIN_IMAGE_TAG` is pinned to a full main SHA in the Coolify env.
- Database: Supabase Postgres, schema `cmap` (`cmap.job` work queue, `cmap.source` one row per email/chat/file, `cmap.chunk`, `cmap.extraction` with `stage='relations'` rows for linking output).
- Pipeline per source: `read_source` → `classify_extract` → `relations`. An email/Teams source counts as "read" only after its `relations` job finishes.
- Threads inside the one process (https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/__main__.py): one main worker (schedules, runs whole-map jobs), 16 readers (`BRAIN_MAIN_READERS`; `read_source`/`classify_extract`), 8 relations workers (`BRAIN_RELATIONS_WORKERS`), one linker (`resolve`), plus lane workers (intake, intake_backfill).

## 2. What we set out to do, and why

Issue #768: email/Teams reading had stalled; staff answers were missing recent mail. The coordinator session ("Theoracle nested session coordination") gave this session: unstick the worker, then find why relations ("linking") jobs looked hung, fix it, release, and prove **0 relations jobs running over 20 minutes across 60 minutes**, with email/Teams relations finishes per hour posted before/after on #768. The proof is now blocked only by **brain crashes**; the coordinator made the crash cause the top item (12:3x AM EST 2026-12-10): find the container exit reason (OOM kill vs exception), memory at crash, the jobs running at the crash, and fix the cause.

## 3. Current state (12:38 AM EST 2026-12-10)

Live: image `94b42306` (https://github.com/u2giants/theoracle/commit/94b4230616317fcc74c095cf74a53797e0364a46), released 11:36 PM EST 2026-12-09 ("Released" comment https://github.com/u2giants/theoracle/issues/768#issuecomment-7575168183), `BRAIN_RELATIONS_WORKERS`=8, drain off. Release slot on #768 is free.

Merged and live this session (all on main):
- #1174 classify readers, bundle cap; #1199 ensure_chain priority, healed read dates, ingest enqueue; #1214 a `read_source` orphaned by 3 restarts is failed instead of requeued forever (https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/worker.py `ORPHAN_FAIL_KINDS`, `requeue_orphans`).
- #1220 `FLEX_BUNDLE_MAX_WINDOWS` 48 → 8 (https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/extract/relations.py).
- #1222 a long message thread runs one 8-window slice per relations job and requeues the rest with the same `created_at` (`_queue_next_slice` in relations.py; test `test_long_flex_thread_runs_one_slice_per_job` in https://github.com/u2giants/theoracle/blob/main/apps/brain/tests/test_llm_batch.py).

Open, not merged: **PR #1225** https://github.com/u2giants/theoracle/pull/1225 (branch `fix/768-sweep-before-claim`) — the orphan sweep runs on its own daemon thread (`_sweep_orphans_after_grace` in worker.py) instead of inside the main worker loop. CI was running at 12:38 AM EST. Test `apps/brain/tests/test_worker_orphan_sweep.py` was not run locally (brain tests need `DATABASE_URL`; CI provides it). Not released.

Proof results so far (counts only, already reported to the coordinator, NOT yet posted on #768):
- Release 94b42306, 11:36 PM–12:36 AM EST: 75 relations jobs finished (all email-origin), longest 13 min, 0 failed, 1,844 `relations` extraction rows (vs 63 in the same span after the 10:06 PM EST release). Checks at 11:51, 12:06, 12:21 AM EST: 0 relations jobs over 20 min. At 12:36 AM EST: 3 over 20 min — **leftovers of the ~12:25 AM EST crash**, not hangs (the sweep had not run; that is what #1225 fixes).
- Before rates (email/Teams relations done per hour, EST, 2026-12-09): 5 PM 106, 6 PM 46, 7 PM 77, 8 PM 31.
- Email/Teams sources at 12:36 AM EST: 25,079 read, 3,498 not read (12.2%). Target: under 2%.
- The 94b42306 hour was dominated by 8 very long email threads (400–970 chunks); 30 of the first 38 relations jobs were their slices. They keep their old queue position, so they finish first; after that small threads bundle up to 15 sources per job again.

## 4. What did NOT work / dead ends

- **Assuming a restart when there was none** (4:18 PM EST 2026-12-09): checked Coolify deploy history; no restart. Always read `restart_count` / `last_restart_at` from `GET /api/v1/applications/<uuid>` first.
- **Coolify `last_restart_at` is not the crash time.** Coolify polls container state every 5 minutes (`:x0:49` / `:x5:49` past the hour, matching `last_online_at`), so the real crash is anywhere in the 5 minutes before. At 9:10 PM EST I misattributed 110 relations claims (21:10:15) to the dead container; they belonged to the restarted one.
- **"Relations hang" was not a hang.** Bundles of up to 48 windows × 3 rounds wrote nothing until the end (p50 5 → 39 min as workers went 4 → 8). Fixed by #1220/#1222; do not chase a deadlock.
- **OpenAI is fine**: flex and default `/v1/responses` with `gpt-6-luna` return HTTP 200 in ~1.2 s (tested 9:2x PM EST); the brain log shows only `200 OK` for `api.openai.com/v1/responses`.
- **No DB problem**: `pg_stat_activity` showed no lock waits and no long queries during the stalls.
- **Coolify logs are capped at 10,000 lines** (`GET /applications/<uuid>/logs?lines=10000`) — about 10–20 minutes of output, dominated by PDF/vision tracebacks; a crash's last lines are gone within minutes. There is **no Coolify metrics endpoint** (404). There is **no thread-dump endpoint** in the brain.
- **Brain tests cannot run on edge-dev4** (no `DATABASE_URL`; `tests/conftest.py` uses a DB fixture for every test). Use CI ("brain tests" check) as the test gate.
- `gh run watch` loops are denied by this machine's permissions; use `ai-pr-wait <pr> --repo u2giants/theoracle --allow-unqueued` in the background.
- An unclaimed drain by another session (9:26 PM EST, reason "release 51b9189") was lifted at 9:31 PM EST without deploying; recorded on #768 (comment 7572889580). Always check `GET /worker/drain` before claiming the slot.

## 5. Root causes and key findings — the crash

Crashes (`last_restart_type: crash`) on 2026-12-09/10, all EST: ~8:32, ~8:35, ~8:40 PM, between 9:05 and 9:10 PM, and between 12:20 and 12:25 AM. `limits_memory` is `0` (no Docker memory limit set on the app), so a crash is most likely the **host/kernel OOM killer** or a native crash, not a Python exception (a Python exception in a worker thread does not kill the process).

Strongest evidence (12:25 AM EST crash): in the 6 minutes before it (05:20–05:26 UTC) the readers claimed **147 `read_source` jobs for ClickUp attachments: 97 images (up to 42 MB each, 450 MB total) and 41 PDFs (up to 42 MB, 265 MB total)**, almost all with `attempts >= 3` (they had been in flight during earlier crashes too). Twelve such reads were claimed in 3 seconds at 12:23:07–10 AM EST. The 9:09–9:10 PM EST window before the earlier crash had the same pattern (186 ClickUp image/PDF reads failing fast, files up to 40 MB). The crashes began around 8:30 PM EST, after the ClickUp attachment sweep (another session's "Track A", bounded 1,000-task jobs on lane `intake_backfill`) started feeding big attachments.

Why memory blows up (code to check, main at 94b42306):
- Images: `MAX_IMAGE_PIXELS = 50_000_000` in https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/read/detect.py#L52 (also set at https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/read/archive.py#L174). A 50-megapixel image decodes to ~150–200 MB in Pillow, then gets re-encoded for the vision call; 16 readers at once can hold several GB.
- PDFs: every page is rendered to a 150 dpi PNG for vision (`_render_page_png`, https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/read/pdf.py#L47-L50); a 42 MB PDF with large pages is heavy, and pdfium also raises "Data format error" on many of these files.
- The whole file is downloaded into memory first (`storage_mod.get_storage().download(storage_path)`, https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/read/pipeline.py#L189).
- The vision calls to Anthropic fail with 429 anyway (Haiku-only workspace, deliberate), so these big reads mostly fail after spending the memory.

Not yet proven: the exit reason. It must be read from Docker on the Coolify server (`docker inspect <container> --format '{{.State.OOMKilled}} {{.State.ExitCode}}'`, exit 137 = killed) or the host kernel log (`dmesg | grep -i oom`). This session had no shell on the Coolify host.

Second, separate defect (fixed in #1225, not released): the orphan sweep ran inside the main worker loop, so after a crash it waited behind the main worker's first long job and crash leftovers stayed "running" (the 3 jobs over 20 min at 12:36 AM EST).

## 6. Exact next steps

1. **Merge and release #1225.** `ai-pr-wait 1225 --repo u2giants/theoracle --allow-unqueued`; if "brain tests" fails, read `gh run view <id> --log-failed`, fix the smallest thing. Merge (squash). Release through the #768 slot: post "Release slot claimed" (signed), `PUT /worker/drain` `{"draining":true,...}`, wait for `running`=0 (relations jobs now finish in ≤13 min, so 10–15 min is enough), set `BRAIN_IMAGE_TAG` to the full main SHA once the "Brain image" run for it shows success, `POST /api/v1/deploy` `{"uuid":"uge6pfm4qapktivto4981mtg","force":false}`, wait for `/health` ok and Coolify status `running:healthy`, undrain, post "Released". You'll know it worked when: 3 minutes after any later crash, no job has `state='running'` with `started_at` before the new boot.
2. **Get the exit reason.** From a session with SSH to the Coolify host (or Coolify's server terminal), find the brain container (`docker ps -a | grep uge6pfm4`), run `docker inspect` for `OOMKilled`/`ExitCode`, and `dmesg -T | grep -i -E 'oom|killed process'` around 12:20–12:25 AM EST 2026-12-10. You'll know it worked when: you can state "OOM-killed, process X, N GB" or "exit code N".
3. **Fix the cause with the smallest change** (if OOM, as expected): cap what one read may hold. Options in order of preference: (a) skip vision for attachments over a size cap (e.g. images > 20 MB or > 25 MP, PDFs > 25 MB) and fail the read with a clear `read_error`, which also stops wasted 429 calls; (b) lower `MAX_IMAGE_PIXELS` and downscale with `Image.thumbnail` before encoding; (c) limit how many big-file reads run at once (a process-wide semaphore around the download + vision step). Add a test, PR, merge after brain tests pass, release as in step 1. You'll know it worked when: Coolify `restart_count` stays unchanged for 2+ hours with the ClickUp sweep running.
4. **Rerun the proof**: 60 minutes after the release, every 15 minutes run
   `select count(*) from cmap.job where kind='relations' and state='running' and started_at < now()-interval '20 min'` (must be 0 each time), plus finished count, longest duration, failed count, and `cmap.extraction` `stage='relations'` rows since release. Then post on #768, counts only, signed: before rates (§3) vs after (email/Teams relations done per hour; join `cmap.job.payload->>'source_id'` to `cmap.source.origin in ('email','teams')`).
5. **Then consider throughput**: if no crash for 2+ hours and the DB is idle, raise `BRAIN_RELATIONS_WORKERS` 8 → 12 in one release (Coolify env PATCH, deploy). Done when unread email/Teams is under 2% (about 570 of 28,577 at 12:36 AM EST); tell the test-questions session ("Oracle #768: submit the 21 test questions").
6. Message the coordinator session ("Theoracle nested session coordination") after each release and after the proof.

## 7. Constraints and gotchas

- Release procedure is mandatory: claim on #768 → drain → pin full SHA → deploy via Coolify API → health + `running:healthy` → undrain → "Released". Never deploy over running jobs unless the coordinator rules so for that release.
- Coolify lists each env key twice (preview and non-preview); read the one with `is_preview: false`. The deploy endpoint is **POST** (GET returns "This endpoint has changed to a POST request").
- Never put email text on GitHub; counts only. Times in EST, computed from the clock, never later than now. Sign GitHub posts: `Posted by Claude Code (<model>) session "<name>" on <machine>.`
- Commit only as Albert; never push to main directly; merge your own PRs after "brain tests" passes. On Windows, write Python-edited files with `newline='\n'` (CRLF warnings otherwise).
- No hold or wait over 30 minutes without re-checking progress.
- If OpenAI or Anthropic credit runs out, report `Blocked —` with the exact provider error and stop. (Anthropic 429 "Haiku-only ... 0 requests per minute" is deliberate, not credit.)

## 8. Access and environment

- Secrets in 1Password vault `vibe_coding`: Coolify API token item `u3aqw63jqnkmnziip3gp5hwb5m` field `credential`; brain drain token item `4lm6bpl7bc25lqne4meumwcd2a` field `BRAIN_SHARED_TOKEN` (header `x-brain-token`); OpenAI key is the Coolify env `OPENAI_API_KEY`. Use `op_run` env references only.
- Coolify API: https://coolify.designflow.app/api/v1 (`/applications/<uuid>`, `/applications/<uuid>/envs`, `/applications/<uuid>/logs?lines=N`, `/deployments/applications/<uuid>?take=N`, `POST /deploy`).
- Drain API: `GET/PUT https://oracle-brain.designflow.app/worker/drain`.
- Supabase MCP (`supabase-oracle`) for read SQL. `gh` authenticated as u2giants.
- No SSH to the Coolify host from this session (needed for step 2).

## 9. Open questions and risks

- (2026-12-10) The OOM theory is strong but unproven; if `docker inspect` shows a non-137 exit, look at native crashes in pypdfium2/Pillow instead (same files, same fix area).
- (2026-12-10) Every crash loses at most one 8-window relations slice now (#1222), but it also restarts the ClickUp reads that caused it; #1214 fails a read after 3 such restarts only once the sweep runs (#1225).
- (2026-12-10) The 8 long email threads (400–970 chunks) hold all 8 relations workers until they finish (~1–2 hours from 11:36 PM EST); unread email/Teams stays flat during that time. This is expected.
- (2026-12-10) ClickUp attachment sweep ("Track A") is owned by another session; coordinate before pausing it.
