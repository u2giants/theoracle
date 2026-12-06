---
issue: 993
status: OPEN
repo: u2giants/theoracle
---

# Oracle #993 / #992: relations back to OpenAI batch, stop empty "done" jobs, update the hetz ai-devops install

Consolidated 2026-12-06 (about 2:55 PM EST) from the edge-dev3 close-nested handoff while that machine is replaced by Windows 11. Self-contained. Three tasks; Tasks 1 and 2 are in the brain, Task 3 is independent.

## 0. Owner decisions

None open. Settled, do not re-ask:
- 2026-12-04 9:18 AM EST Albert: "once this initial bulk job is done and we can start moving the system forward we should go back to batch for ongoing work that is not time-sensitive". Task 1 carries this out.
- 2026-12-04 Albert approved restarting the brain while two long jobs run (`function_assign`, `classify_extract` resume per chunk).
- Albert raised OpenAI credit and the OpenRouter daily limit. His ChatGPT subscription cannot pay for API calls; never suggest it.
- 2026-12-04 4:06 PM EST Albert asked for one central OpenRouter routing system (rename "preferred" to "validated performance"; always order by live price; if the price check is older than 8 hours use the full price-sorted list; a central prober tests from cheapest up). Shipped as https://github.com/popcre/shared-db/pull/7501 (merged, applied in production).

## 1. Context

Oracle (https://github.com/u2giants/theoracle) is POP Creations' company brain. The Python brain (`apps/brain`) runs on Coolify (app uuid `uge6pfm4qapktivto4981mtg`, https://oracle-brain.designflow.app, image `ghcr.io/u2giants/theoracle-brain:<sha>` pinned by Coolify env `BRAIN_IMAGE_TAG`). Jobs are rows in `cmap.job` (`state`, `kind`, `payload`, `attempts`, `error`, `started_at`, `finished_at`, `run_after` NOT NULL, `lane`). Read https://github.com/u2giants/theoracle/blob/main/AGENTS.md first. Release procedure: https://github.com/u2giants/theoracle/blob/main/docs/deployment.md, section "Brain service" (drain, running==0, pin tag, deploy, health, undrain).

## 2. Done-when

1. Brain logs show new relations jobs submitting OpenAI batches, the queue stays near zero; result posted on https://github.com/u2giants/theoracle/issues/993 , then it is closed.
2. Tests cover all-chunks-failed and billing errors; in production a forced provider error leaves jobs queued or failed, never done; https://github.com/u2giants/theoracle/issues/992 closed.
3. The hetz server runs the current ai-devops and a live call from hetz shows the validated cheapest-first order; proof posted on https://github.com/popcre/shared-db/issues/7499 , then closed.

## 3. Verified state (2026-12-06, 2:55 PM EST)

- #992, #993 OPEN, no comments or PRs since the handoff PR https://github.com/u2giants/theoracle/pull/998 merged 19:21Z. popcre/shared-db #7499 OPEN (handover comment https://github.com/popcre/shared-db/issues/7499#issuecomment-7463297457). PR 7501 MERGED.
- Relations backlog (about 6,700 jobs) cleared; at 2:19 PM EST 0 queued, 0 running `relations` jobs; one `function_assign`, one `classify_extract` and intake still running. Brain healthy, undrained.
- Production Coolify env: `BRAIN_RELATIONS_BATCH_ENABLED=false`, `BRAIN_RELATIONS_WORKERS=12`, `BRAIN_DB_POOL_SIZE=13`.
- Landed: theoracle PRs https://github.com/u2giants/theoracle/pull/955 (compose passes workers/pool), https://github.com/u2giants/theoracle/pull/969 (preferred providers cheapest first), https://github.com/u2giants/theoracle/pull/976 (accept `validated` status), #977 and #978 (merged); shared-db 7501; consumers synology-monitor #49, popdam3 #1780/#1781, ai-devops #3122, designflow-item-master #372 to #374, designflow-backend #756 to #758, central_admin #11 to #15 (per the child session's report).
- Handover says: hetz ai-devops install is about 74 commits behind and lacks popcre/ai-devops#312, so AI calls from hetz do not use the validated-performance order (blocked providers still avoided). A card "Update hetz ai-devops install" was proposed, never started.

## 4. Remaining steps, in order

### Task 1: relations back to OpenAI batch (#993). Ready now. Env change only, no branch.
1. Confirm 0 queued `relations` jobs.
2. Via the Coolify API, set `BRAIN_RELATIONS_BATCH_ENABLED=true` and `BRAIN_RELATIONS_WORKERS=4` (both preview and non-preview env rows exist).
3. Redeploy with the drain procedure; restart with the long jobs running (owner-approved).
4. Verify batches submit, post counts on #993, close it. Delete this handoff only if Task 2 is also done.

### Task 2: jobs must not finish `done` when every chunk fails or credit runs out (#992)
Fresh branch from `main`. Code: `apps/brain/brain/extract/relations.py`, the "finished as partial" path that marks the job done. Make an all-chunks-failed result, or a billing error (402/403 key limit, 429 insufficient_quota), fail retryably or pause the lane. Add tests. Prove in production with a forced provider error. Prefer doing this before Task 1 if credit is low, since empty "done" jobs recur otherwise.

### Task 3: bring the hetz server's ai-devops install up to date (independent)
Repo https://github.com/popcre/ai-devops (its install and sync docs; use the sync-dotfiles / install route). Then a live AI call from hetz must show the validated cheapest-first order. Post the proof on shared-db #7499 and close it. Caution: the hetz install path has quirks (see the ai-devops memory notes on hetz provider paths); install from a machine that can reach it.

## 5. Traps and learnings

- `BRAIN_DB_POOL_SIZE=24` made `/health` report `db:false`: the Supabase session pooler caps clients at 15 (EMAXCONNSESSION). 13 works; 16 relations workers is impossible without a pooler or plan change. Keep pool at 15 clients or fewer.
- Draining and waiting for running==0 never finishes (`function_assign` runs for days). Restart with jobs running (owner-approved); jobs resume per chunk.
- Coolify reports `running:healthy` before the new container serves traffic. Wait for deploy status `finished`, then check health.
- When OpenAI ran out of credit and the OpenRouter key hit its cap, relations jobs finished `done` with zero output; 1,312 were requeued by hand (Task 2 is the root fix). If it recurs before Task 2 lands, requeue by matching `finished_at` with a short duration.
- Supabase MCP `execute_sql` is read-only; writes use psql through the 1Password `op_run` tool with the session-pooler reference (`op://vibe_coding/qcuyabwseaptvuzvtjejffi2ou/oracle_session_pooler`).
- The DeepInfra cost came from shared-registry `prefer` rows applied in table order (`apps/brain/brain/provider_registry.py`, `resolve_directive`); GLM subscription 429s push GLM-flash work to OpenRouter. Registry contract: https://github.com/popcre/shared-db/blob/main/docs/ai-provider-registry.md . The price prober's first run wrongly blocked 9 providers; blocks were removed and fixed. Watch the next runs.
- Never push to main; branch, PR, `ai-gh pr merge <n> --auto --squash`, then `bin/ai-pr-wait <n>`. Never wait over 30 minutes. Never change the OpenRouter guardrail. Sign GitHub posts with `$AI_GH_SIGNATURE`. Times in EST.

## 6. Access

1Password vault `vibe_coding` via `op_run` with references only: brain token `op://vibe_coding/4lm6bpl7bc25lqne4meumwcd2a/BRAIN_SHARED_TOKEN` (header `x-brain-token`); Coolify token `op://vibe_coding/u3aqw63jqnkmnziip3gp5hwb5m/credential`; Coolify API `http://100.66.37.58:8000/api/v1` (tailnet address; confirm it is still reachable from the Windows machine, otherwise go through the hetz server).

## 7. Source handoff replaced

- 2026-12-06T1920Z-edge-dev3-claude-close-nested-relations-routing.md

## 8. Windows notes

- Brain tests need a local Postgres: edge-dev3 used the `rf-pg` Docker container on port 55902 with `DATABASE_URL` pointing at it. Recreate with Docker Desktop or in WSL, otherwise tests error "DATABASE_URL is not set".
- The Coolify API address is a Tailscale IP: Tailscale must be installed and logged in on Windows.
- Task 3 touches the ai-devops install on hetz (Linux), not the Windows machine.

## Next-session prompt

```
Repo: u2giants/theoracle (Albert Hazan's Oracle company-brain project); Task 3 touches popcre/ai-devops and popcre/shared-db. Fresh worktree off main; read AGENTS.md first.
Read this handoff from the repo's HANDOFF.d on GitHub: the file named *-edge-dev3-claude-993-relations-routing.md (ask for the path if not found).
Issues: https://github.com/u2giants/theoracle/issues/993 and /992, and https://github.com/popcre/shared-db/issues/7499.
First: confirm 0 queued relations jobs and brain health, then do Task 1 (switch relations back to OpenAI batch via the Coolify env and drain procedure). Tasks 2 and 3 follow. Never ask Albert for technical approvals; 120 words max, plain words, times in EST.
```
