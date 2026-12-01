---
issue: 752
status: OPEN
owner: issue-752-live-proof
---

# Handoff — Issue #752 (`process_pass` `contradiction_relation_a_fkey`): 24-hour live proof

Written 2026-11-30 11:38 PM EST (`2026-12-01T04:38Z`) on `edge-dev` by Antigravity session `187cebfa`.
Tracking issue: https://github.com/u2giants/theoracle/issues/752
Successor rule: delete this file in the closing PR/commit once the 24-hour production live proof passes and issue #752 is closed with evidence.

## 0. ⚠️ BUSINESS DECISIONS ONLY THE OWNER CAN MAKE

None — nothing in this workstream needs the owner.

## 1. What this application is

The Oracle (`https://github.com/u2giants/theoracle`) is the Company Map for POP Creations / Spruce Line. It ingests company documents, flowcharts, messages, and meeting transcripts into a structured business knowledge map, answers employee questions from that map, and interviews staff over Microsoft Teams to fill gaps.

- **Web app (`apps/web`):** Next.js deployed on Vercel (`prj_rP6Jlima7iK1paffEPhLqxlswGsC`, `https://oracle.designflow.app`).
- **Brain service (`apps/brain`):** Python worker + FastAPI service (`oracle-brain`, Coolify UUID `uge6pfm4qapktivto4981mtg`, `https://oracle-brain.designflow.app`), built as `ghcr.io/u2giants/theoracle-brain`.
- **Database / auth / storage:** Supabase (`theoracle`, N. Virginia) plus FalkorDB graph store on Coolify.

## 2. What we set out to do this session, and why

Production `process_pass` jobs in `apps/brain` were failing 1–3 times per day since 2026-11-26 (16 failed jobs total in `cmap.job`) with PostgreSQL `ForeignKeyViolation` on `contradiction_relation_a_fkey` after the AI call had already succeeded.

Goal of https://github.com/u2giants/theoracle/issues/752:
1. Reproduce the failure with an automated test.
2. Fix the foreign-key ordering/guard in [`apps/brain/brain/process_pass.py`](https://github.com/u2giants/theoracle/blob/d458501f2ef6a3106f2b0a2589935055dcfae816/apps/brain/brain/process_pass.py).
3. Ship to `oracle-brain` using the Brain worker drain switch (PR #747: https://github.com/u2giants/theoracle/pull/747).
4. Prove live in production: zero new `contradiction_relation_a_fkey` failures for 24 hours.

Steps 1–3 are complete and deployed; step 4 requires waiting until after `2026-12-01 11:36 PM EST` (24 hours post-deploy).

## 3. Current state — what is true right now

- **Code merged on `main`:** PR #753 (https://github.com/u2giants/theoracle/pull/753) squashed into `main` as commit [`d458501f2ef6a3106f2b0a2589935055dcfae816`](https://github.com/u2giants/theoracle/commit/d458501f2ef6a3106f2b0a2589935055dcfae816) at `2026-11-30 11:06 PM EST` (`2026-12-01T04:06:28Z`).
- **CI checks on PR #753:** All passed (`brain tests`, `company map browser test`, `brain image`, `Build @oracle/web`, `verify`, `ai-review`: `APPROVE`).
- **Local tests verified before merge:** `uv run ruff check .` passed; `uv run pytest tests/test_flows.py tests/test_contradictions.py tests/test_schema.py tests/test_worker_drain.py` (28 passed against Postgres 18 + pgvector).
- **Container image published:** GitHub Actions `brain-image.yml` run [`46573345105`](https://github.com/u2giants/theoracle/actions/runs/46573345105) published `ghcr.io/u2giants/theoracle-brain:d458501f2ef6a3106f2b0a2589935055dcfae816`.
- **Deployed to production (`oracle-brain`):**
  - Drained via `PUT https://oracle-brain.designflow.app/worker/drain` at `11:07 PM EST`; waited for an in-flight `meeting_sweep` job (`8d34bca1-5bde-4bb2-a942-2ef0535553e7`) to finish (`active_total == 0` at `11:34 PM EST`).
  - Pinned `BRAIN_IMAGE_TAG=d458501f2ef6a3106f2b0a2589935055dcfae816` (previous tag was `d61a90d01c6890973068f1e07a4e006a5ad2e7c4`) and deployed via Coolify deployment `8fxgislqsf44f4sdad2ocgqo` (finished `2026-12-01T04:35:21Z`).
  - Verified `GET https://oracle-brain.designflow.app/health` → `{"ok":true,"db":true,"graph":true}` and `GET /worker/drain` → `200` (`draining: true`).
  - Undrained via `PUT /worker/drain` (`{"draining": false}`) at `2026-11-30 11:36:56 PM EST`. Verified `cmap.job` immediately resumed (`directory_sync` done, `intake_ingest` running, `ensure_chain` queued).
- **Issue #752 state:** Remains `OPEN` with `- [ ] live proof` comment posted (`https://github.com/u2giants/theoracle/issues/752#issuecomment-7300931686`).
- **Remaining work:** Complete the 24-hour production observation window after `2026-12-01 11:36 PM EST` and close #752 if clean.

## 4. Everything we tried that did NOT work

1. **Running `pg_ctl start` in a standalone shell call on Windows:** The test Postgres child process was terminated when that command returned, causing subsequent `pytest` runs to hit `PoolTimeout` / `ConnectionTimeout`. Workaround: start `postgres.exe` as a daemon task for the duration of test execution, then stop it and delete the temp directory afterward.
2. **Running `ai-gh pr merge 753 --auto` and `ai-pr-wait 753 --allow-unqueued`:** `u2giants/theoracle` has `allow_auto_merge: false`, so `--auto` cannot queue a PR, and `ai-pr-wait --allow-unqueued` stays open waiting for `state=MERGED` even after `checks=SUCCESS`. Workaround: monitor `checks=SUCCESS`, then merge explicitly with `gh pr merge 753 --squash --delete-branch`.
3. **Checking `ai-task-gates check --before deploy` under initial `code` class:** Blocked as expected because `deploy` is outside `code`. Redeclared with `ai-task-gates start --class deployment` before running the Coolify deploy.
4. **Calling `PUT /worker/drain` and immediately deploying:** There was 1 `meeting_sweep` job already running (`8d34bca1-5bde-4bb2-a942-2ef0535553e7`), and `meeting_sweep` typically runs 31–33 minutes. Waiting for `active_total == 0` (~27 minutes) avoided killing an active sweep mid-run.

## 5. Root causes and key findings

- **`cmap.flow_step.evidence_relation_ids` holds both `cmap.relation` and `cmap.mention` UUIDs** ([`apps/brain/brain/sql/033_process_flows.sql#L32`](https://github.com/u2giants/theoracle/blob/d458501f2ef6a3106f2b0a2589935055dcfae816/apps/brain/brain/sql/033_process_flows.sql#L32)), whereas **`cmap.contradiction.relation_a` and `relation_b` both reference `cmap.relation(id)`** ([`apps/brain/brain/sql/032_contradictions.sql#L31-L32`](https://github.com/u2giants/theoracle/blob/d458501f2ef6a3106f2b0a2589935055dcfae816/apps/brain/brain/sql/032_contradictions.sql#L31-L32)).
- In production, `cmap.flow_step` row `6d8fecf3-b8f7-4cd4-8da0-14f1b07147f4` (on `process_flow` `6d76c27d-c270-4b87-abab-fc42f73c3fef`, `version=1715`) has `1,016` UUIDs in `evidence_relation_ids` (`528` in `cmap.relation`, `488` in `cmap.mention`), with `cmap.mention` id `8ad2e88d-a551-4f55-a584-222c9e73458e` at index 1.
- Previously, `_first_evidence` in [`apps/brain/brain/process_pass.py`](https://github.com/u2giants/theoracle/blob/d458501f2ef6a3106f2b0a2589935055dcfae816/apps/brain/brain/process_pass.py) returned `ids[0]` unconditionally. With 227 pending `process_pass` sources in production, each sweep re-attempted the next pending source, hit a merge conflict touching step `6d8fecf3-...`, failed on `contradiction_relation_a_fkey`, rolled back the source's `read_notes['process_pass']` marker, and repeated on the next sweep.
- The fix in [`d458501f2ef6a3106f2b0a2589935055dcfae816`](https://github.com/u2giants/theoracle/commit/d458501f2ef6a3106f2b0a2589935055dcfae816) addresses all three layers:
  1. `validate_steps` places `relation` IDs before `mention` IDs on newly validated steps.
  2. `_existing_relation_ids` + `_first_evidence(..., valid_relations=...)` in `_write_flow`/`_merge_steps` skips leading `mention` IDs on already-stored rows and picks the first valid `cmap.relation` ID so conflicts are still recorded.
  3. `_record_conflicts` guards inserts with `WHERE EXISTS (SELECT 1 FROM cmap.relation ...)` on both endpoints and skips ungroundable conflicts with a warning instead of failing the transaction.
- Note on other historical `process_pass` failures seen in prod `cmap.job` (out of scope for #752, listed for awareness only): 14 `process pass response is not JSON` (before #592 repair or persistent), 6 OpenRouter HTTP 403 `Key limit exceeded (daily limit)`.

## 6. Exact next steps

1. **Wait until after `2026-12-01 11:36 PM EST` (`2026-12-02T04:36:56Z`)** so a full 24-hour window has elapsed since `oracle-brain` undrained on `d458501f2ef6a3106f2b0a2589935055dcfae816`.
   - Gate: current EST time is after `2026-12-01 11:36 PM EST`.
2. **Verify production health and `cmap.job` history (read-only):**
   - Check `GET https://oracle-brain.designflow.app/health` returns `{"ok":true,"db":true,"graph":true}` and Coolify `oracle-brain` (`uge6pfm4qapktivto4981mtg`) `BRAIN_IMAGE_TAG` is still `d458501f2ef6a3106f2b0a2589935055dcfae816` (`running:healthy`).
   - Query production Postgres (`cmap.job`) via 1Password item `qcuyabwseaptvuzvtjejffi2ou` (`oracle_session_pooler`) for all `process_pass` jobs created or finished after `2026-12-01 04:36:56+00`:
     - Confirm zero rows have `error LIKE '%contradiction_relation%'`.
     - Confirm whether `process_pass` jobs ran and succeeded (`state = 'done'`) and whether pending `process_pass` sources decreased.
   - Gate: `0` `contradiction_relation_*_fkey` errors in the 24h window.
   - If any `contradiction_relation_*_fkey` error DID occur after `2026-12-01 04:36:56+00`, capture the failing `job.id`, `error`, and `process_flow`/`flow_step` row, keep #752 open, and diagnose the new case.
3. **Close issue #752 and retire this handoff:**
   - Post the verified 24-hour query results on https://github.com/u2giants/theoracle/issues/752, mark live proof complete, and close issue #752.
   - Open a PR deleting this `HANDOFF.d/` file per the successor rule in [`AGENTS.md`](https://github.com/u2giants/theoracle/blob/main/AGENTS.md) and merge it to `main`.
   - Gate: `gh issue view 752 --repo u2giants/theoracle` shows `STATE: CLOSED` and this handoff file is deleted on `main`.

## 7. Constraints and gotchas in force

- Follow [`docs/agents/13-deployment.md`](https://github.com/u2giants/theoracle/blob/main/docs/agents/13-deployment.md) and [`docs/deployment.md`](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md) for any Brain release (always use the Brain worker drain switch #747).
- Production DB access is read-only unless explicitly authorized; never print secrets or connection strings.
- Never push directly to `main`; every change goes through a PR.
- Sign every GitHub issue/PR comment using `ai-gh-signature` format.

## 8. Access and environment

- **Repo:** `https://github.com/u2giants/theoracle` (worktree was on `edge-dev`).
- **1Password vault:** `vibe_coding` (no secret values stored here):
  - Production Postgres session pooler: item `qcuyabwseaptvuzvtjejffi2ou` (`Supabase DB Direct URL - The Oracle (CURRENT PROD, theoracle, eqccjfbyrywsqkxxpjvg)`), field `oracle_session_pooler`.
  - Coolify deploy token: item `u3aqw63jqnkmnziip3gp5hwb5m` (`Coolify API token - Oracle deploy - release sessions only (theoracle)`), field `credential` (Coolify API: `http://100.66.37.58:8000/api/v1` or `http://178.156.180.212:8000/api/v1`, app UUID `uge6pfm4qapktivto4981mtg`).
  - Brain API token: item `4lm6bpl7bc25lqne4meumwcd2a` (`Oracle Brain shared token - The Oracle (BRAIN_SHARED_TOKEN)`), field `BRAIN_SHARED_TOKEN`, endpoint `https://oracle-brain.designflow.app`.

## 9. Open questions and risks

- **Risk (low):** Because `227` sources were pending `process_pass`, the next `process_pass` sweep could hit unrelated OpenRouter daily-limit or non-JSON errors on other sources, or run while `app_status` is still transitioning from `running:starting` to `running:healthy`. Verify Coolify status is `running:healthy` as part of Next Step 2.
- **Rollback:** If any regression occurs in `oracle-brain`, drain via `PUT /worker/drain`, pin `BRAIN_IMAGE_TAG` back to `d61a90d01c6890973068f1e07a4e006a5ad2e7c4`, redeploy `uge6pfm4qapktivto4981mtg`, verify `/health`, and undrain.
