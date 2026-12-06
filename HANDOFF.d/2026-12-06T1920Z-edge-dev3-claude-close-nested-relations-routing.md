---
issue: 993
status: OPEN
owner: claude/close-nested-relations-speedup
---

# Close-nested handoff: relations speed-up, provider routing, leftovers

Coordinator session (edge-dev3, Claude) closed 2026-12-06. One linked child
session ran the company-wide provider-routing redesign; its report is in
"Child report" below.

## 0. ⚠️ BUSINESS DECISIONS ONLY THE OWNER CAN MAKE

None. Nothing in this workstream needs the owner. Ask him nothing unless a new
business-meaning choice appears.

Already settled. Do NOT re-ask:
- 2026-12-04 9:18 AM EST, Albert: "once this initial bulk job is done and we
  can start moving the system forward we should go back to batch for ongoing
  work that is not time-sensitive". Task 1 carries this out.
- 2026-12-04, Albert approved restarting the brain while two long jobs ran
  (function_assign and classify_extract resume per chunk).
- 2026-12-04, Albert raised OpenAI credit and the OpenRouter daily limit.
- 2026-12-04 4:06 PM EST, Albert asked for one central OpenRouter routing
  system:
  - rename "preferred" to "validated performance";
  - always order by live price;
  - if the price check is older than 8 hours, use the full price-sorted list;
  - a central prober tests from the cheapest provider up.
  This shipped as popcre/shared-db#7499.
- Albert's ChatGPT subscription cannot pay for API calls. Do not suggest it.

## 1. What this application is

The Oracle ("theoracle", repo https://github.com/u2giants/theoracle) is POP
Creations' company brain. It reads company sources and extracts facts and
relations into the Supabase `cmap` schema.

- Python brain service: `apps/brain`. Runs on Coolify:
  - app uuid `uge6pfm4qapktivto4981mtg`;
  - public URL https://oracle-brain.designflow.app;
  - image `ghcr.io/u2giants/theoracle-brain:<sha>`, pinned by the Coolify env
    `BRAIN_IMAGE_TAG`.
- Jobs live in `cmap.job`, with columns `state`, `kind`, `payload`,
  `attempts`, `error`, `started_at`, `finished_at`, `run_after` (NOT NULL),
  and `lane`.
- Release procedure:
  https://github.com/u2giants/theoracle/blob/main/docs/deployment.md
  (section "Brain service"): drain → running==0 → pin tag → deploy → health →
  undrain.

## 2. What we set out to do, and why

The relations backlog (about 6,700 jobs) was blocked behind hours-long OpenAI
batches. Albert asked to:
- move relations off batch;
- speed relations up;
- later return to batch;
- find out why GLM flash ran on DeepInfra, an expensive provider;
- redesign provider routing centrally.

## 3. Current state (verified 2026-12-06 2:19 PM EST)

- The relations backlog is cleared: 0 queued, 0 running `relations` jobs.
  Still running are one `function_assign` job, one `classify_extract` job and
  intake.
- Brain is healthy (`/health` ok) and undrained.
- Production Coolify env:
  - `BRAIN_RELATIONS_BATCH_ENABLED=false`
  - `BRAIN_RELATIONS_WORKERS=12`
  - `BRAIN_DB_POOL_SIZE=13`
- Landed (merged and deployed):
  - https://github.com/u2giants/theoracle/pull/955: compose passes the
    workers and pool settings through.
  - https://github.com/u2giants/theoracle/pull/969: preferred providers are
    tried cheapest first.
  - https://github.com/u2giants/theoracle/pull/976: accept the `validated`
    status.
  - The child's work on popcre/shared-db#7499 (see Child report).
- Docs fix in this handoff's PR (branch `claude/close-nested-relations-speedup`):
  https://github.com/u2giants/theoracle/blob/main/docs/configuration.md row
  `BRAIN_RELATIONS_WORKERS`, which wrongly said pool 24.

## 4. What did NOT work

- `BRAIN_DB_POOL_SIZE=24` made `/health` report `db:false`. The Supabase
  session pooler caps clients at 15 (EMAXCONNSESSION). 13 works. So 16
  relations workers is not possible without a pooler or plan change.
- Draining and waiting for running==0 never finishes, because
  `function_assign` runs for days. Restart with jobs running instead (owner
  approved); jobs resume per chunk.
- Coolify reports deploy status `running:healthy` before the new container
  serves traffic. Wait for `finished`, then check health.
- When OpenAI ran out of credit and the OpenRouter key hit its cap, relations
  jobs finished `done` with zero output. 1,312 were requeued by hand. The root
  bug is open as Task 2.
- The Supabase MCP `execute_sql` is read-only. Run writes with psql through
  1Password `op_run` (DB URL `op://vibe_coding/qcuyabwseaptvuzvtjejffi2ou/oracle_session_pooler`).

## 5. Root causes and key findings

- The DeepInfra cost came from shared-registry `prefer` rows being applied in
  table order:
  https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/provider_registry.py
  (`resolve_directive`).
- GLM subscription 429s push most GLM flash work to OpenRouter.
- Registry contract: https://github.com/popcre/shared-db/blob/main/docs/ai-provider-registry.md

## 6. Open tasks (in order)

### Task 1: switch relations back to OpenAI batch (#993). Ready now.
Issue: https://github.com/u2giants/theoracle/issues/993. Branch: none; this is
an env change only.
1. Confirm 0 queued `relations` jobs.
2. Through the Coolify API, set `BRAIN_RELATIONS_BATCH_ENABLED=true` and
   `BRAIN_RELATIONS_WORKERS=4` (both preview and non-preview rows exist).
3. Redeploy through the drain procedure in docs/deployment.md. Restart with
   the long jobs running, which is owner-approved.

Done when: the brain logs show new relations jobs submitting OpenAI batches,
the queue stays near zero, and the result is posted on #993, which is then
closed. Delete this handoff file if Task 2 is also done.

### Task 2: jobs must not finish `done` when every chunk fails or credit runs out (#992)
Issue: https://github.com/u2giants/theoracle/issues/992. Branch: fresh from
main.
- Code: `apps/brain/brain/extract/relations.py`, where the "finished as
  partial" path marks the job done.
- Make an all-chunks-failed result, or a billing error (402/403 key limit, 429
  insufficient_quota), fail retryably or pause the lane.
- Add tests.

Done when: tests cover both cases, and in production a forced provider error
leaves jobs queued or failed, never done.

### Task 3: bring the hetz server's ai-devops install up to date (from the child). Independent of Tasks 1 and 2.
The hetz server's ai-devops install is 74 commits behind, so AI calls from
hetz do not use the validated-performance order. Blocked providers are still
avoided. The child proposed a card "Update hetz ai-devops install" that was
never started. Repo: https://github.com/popcre/ai-devops (its install and
sync docs).

Done when: hetz runs the current ai-devops, and a live call from hetz shows
the validated cheapest-first order. Post the proof on popcre/shared-db#7499,
then close that issue.

## 7. Constraints and gotchas

- Never push to main; branch, open a PR, then
  `ai-gh pr merge <n> --auto --squash` and `ai-pr-wait <n>`.
- Never release the brain without a drain. Keep the pool at 15 clients or
  fewer.
- Quote every time in EST. Sign GitHub posts with `$AI_GH_SIGNATURE`.
- Run tests against a local Postgres: `DATABASE_URL` from the `rf-pg` docker
  container on port 55902. Without it, tests error with "DATABASE_URL is not
  set".

## 8. Access and environment

1Password vault `vibe_coding`, used through `op_run` with references only:
- brain token: `op://vibe_coding/4lm6bpl7bc25lqne4meumwcd2a/BRAIN_SHARED_TOKEN`
  (header `x-brain-token`);
- Coolify token: `op://vibe_coding/u3aqw63jqnkmnziip3gp5hwb5m/credential`
  (API http://100.66.37.58:8000/api/v1);
- DB session pooler: see §4.

## 9. Open questions and risks

- If the OpenRouter key or OpenAI credit runs out again before Task 2 lands,
  jobs complete empty. Requeue them by matching `finished_at` with a short
  duration.
- The price prober's first run wrongly blocked 9 providers. The child removed
  the blocks and fixed it (see the child report). Watch the next runs.

## Tree closed

- This coordinator session: closed. Branch `claude/close-nested-relations-speedup` holds this handoff and the docs fix.
- Validated-performance provider list + 8-hour prober: closed, work landed; see Child report.

## Child report

Session "Validated-performance provider list + 8-hour prober" (shared-db
session 80075d32). Its report was verified on GitHub on 2026-12-06 2:20 PM EST.

- Repo: popcre/shared-db. Branch `ai/7499-registry-validated-prices` landed
  and the remote branch is deleted.
- Shipped: https://github.com/popcre/shared-db/pull/7501 (merged; production
  apply verified by the child).
- Consumers merged and deployed per the child:
  - synology-monitor #49
  - popdam3 #1780, #1781
  - ai-devops #3122
  - theoracle #977, #978 (both verified MERGED)
  - designflow-item-master #372–#374
  - designflow-backend #756–#758
  - central_admin #11–#15
- Handover note:
  https://github.com/popcre/shared-db/issues/7499#issuecomment-7463297457
- Open: only the hetz install (Task 3 above). Issue #7499 stays OPEN until
  Task 3 is done.
- Claims and locks: none (claim #7500 closed).
