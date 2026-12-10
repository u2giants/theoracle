---
summary: "Entity merge fix (#1189) is merged and live. Open follow-up: the brain's function_assign job now fails on a database statement timeout instead of OpenAI credit."
kind: handoff
issue: 768
status: OPEN
owner: claude/optimistic-agnesi-387f30 (entity-merge fix session)
read-when: "Fixing the function_assign statement timeout, or checking whether entity merge keeps every reference."
---

# Oracle — entity merge fix done; function_assign timeout is next

## 0. Business decisions only the owner can make

None — nothing in this workstream needs the owner.

**Already settled — do NOT re-ask:**
- 2026-12-10, about 11:40 AM EST: Albert added OpenAI credit ("I added OpenAI credit"). Credit errors stopped; do not ask about OpenAI credit again unless new `no credits` errors appear in `cmap.job.error`.
- 2026-12-09: the duplicate-Person merge that triggered the merge fix was owner-approved and is recorded on [#768](https://github.com/u2giants/theoracle/issues/768). GitHub posts on #768 use counts only, never people's names.

## 1. What this application is

Oracle ([u2giants/theoracle](https://github.com/u2giants/theoracle)) is POP Creations' company brain. It reads email, Teams, ClickUp and other sources, extracts facts into a "company map" (Postgres schema `cmap` on Supabase), and answers business questions. The Python brain service ([`apps/brain`](https://github.com/u2giants/theoracle/tree/main/apps/brain)) runs on Coolify at https://oracle-brain.designflow.app (Coolify application uuid `uge6pfm4qapktivto4981mtg`, image `ghcr.io/u2giants/theoracle-brain:<full main SHA>`). Background work runs as rows in `cmap.job` (columns `kind`, `state` = queued/running/done/failed, `attempts`, `error`, `lane`, `run_after`, `started_at`, `finished_at`).

## 2. What this session set out to do, and why

Task from the parent coordinator session: fix `merge_entity` (POST `/entities/{id}/merge`), which deleted the merged-away entity after moving only its mentions and aliases. The foreign keys on `cmap.entity` then cascade-deleted its function tags (`cmap.entity_function`) and its role row (`cmap.person_role_map`), and set decision, flow-step and process-event references to null. On 2026-12-09 an operator had to hand-copy 12 `entity_function` rows and repoint 1 `decision_record` before an owner-approved merge. Done when the PR is merged, tests pass, the brain is deployed, and a counts-only note is posted on #768.

## 3. Current state — what is true right now

**Merge fix: DONE and live.**
- [PR #1189](https://github.com/u2giants/theoracle/pull/1189), squash-merged as [`53c693e1`](https://github.com/u2giants/theoracle/commit/53c693e13e77eaa31b6394448dd2a3bebaf9c56b). Code: `_ENTITY_REF_COLUMNS` and `_repoint_references` in [`apps/brain/brain/api/entities.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/api/entities.py), called from `merge_entity` just before the source row is deleted. Test: `test_admin_merge_moves_references` in [`apps/brain/tests/test_resolve.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/tests/test_resolve.py). All CI checks passed, including brain tests.
- Released 2026-12-10 11:14 AM EST: `BRAIN_IMAGE_TAG` pinned to `53c693e13e77eaa31b6394448dd2a3bebaf9c56b`, Coolify deployment `9g7dupcxl18sq1fttksvdgd8` finished, health `{"ok":true,"db":true,"graph":true}`, undrained, jobs running again. Posted: [Released + merge-fix note](https://github.com/u2giants/theoracle/issues/768#issuecomment-7592472016). Release slot is free.
- Not proven with a real merge in production (no duplicate is pending). The unit test covers it.

**Open follow-up (not started): `function_assign` job statement timeout.**
- `function_assign` (code: [`apps/brain/brain/function_assign.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/function_assign.py)) tags entities with business functions. It used to fail on OpenAI HTTP 429 "no credits remaining". After credit was added, the next copy ran from 11:50 AM to 12:11 PM EST on 2026-12-10 and ended `failed` after 5 attempts with `canceling statement due to statement timeout`.
- A fresh `function_assign` job (attempts 0) is queued behind about 1,900 other main-lane jobs. Expect it to fail the same way.
- No OpenAI credit errors in `cmap.job` since about 11:40 AM EST on 2026-12-10 (checked at 1:12 PM EST: 0 credit errors, 422 jobs done in 90 minutes).
- A proposal card "Fix function_assign database statement timeout" was offered to Albert in the Claude app (task `task_5de7a649`). If he started it, that session owns this item; check #768 for its claim before starting.

## 4. Everything we tried that did NOT work

- First CI run of PR #1189 failed: the test inserted `person_role_map.origin = 'test'`, which the check constraint rejects (allowed: `directory`, `extracted`, `admin`; see [`048_role_lifting_and_authority_rules.sql`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/sql/048_role_lifting_and_authority_rules.sql)). Fixed to `'admin'`.
- Second CI run failed at the Ruff step on two errors in files this PR did not touch (`tests/test_intake_spend.py` UP012). `main` had already fixed them; rebasing onto `main` cleared it. Two other unrelated test failures on that first run (`test_citation_and_parallel_map`, `test_intake_ingest`) also disappeared after rebasing.
- The release drain sat at `running` = 7 for about 15 minutes (one `resolve`, five `read_source`, and the credit-starved `function_assign`). The brain container then restarted on its own about 11:09 AM EST (Traefik returned `503 no available server` for about 1 minute; Coolify reported `running:healthy` the whole time). The drain flag survived the restart, and the 180 s orphan requeue brought `running` to 0 at 11:13 AM EST. The cause of the restart was not investigated.

## 5. Root causes and key findings

- Foreign keys into `cmap.entity` (read from production `pg_constraint`): CASCADE on `entity_alias`, `entity_function`, `person_role_map` (person and role), `process_flow.process_entity_id`, `resolve_decision.candidate_entity_id`. SET NULL on `decision_record` (decider person/role, subject), `flow_step` (performer, performer_role, system, step), `person_role_map.previous_role_entity_id`, `process_event` (actor person/role), `process_event_object.entity_id`. The array `flow_step.observed_person_entity_ids` has no FK. `resolve_decision` was left to cascade on purpose: it is resolver audit data.
- `entity_function` PK is (`entity_id`, `function_id`), so copies use ON CONFLICT DO NOTHING. `person_role_map` PK is `person_entity_id`: the destination keeps its own row, and the source's moves only if the destination has none.
- Statement timeouts in brain code: [`db.py#L80`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/db.py#L80) sets `statement_timeout = '15min'`. The failed `function_assign` ran for about 21 minutes over 5 attempts, so the 15-minute limit (or the pooler's default) is the likely ceiling. Unverified.

## 6. Exact next steps (function_assign timeout)

1. Check #768 and the linked sessions for a claim on this item. If one exists, stop. Otherwise post a claim on #768.
2. Find the statement that times out. Read [`function_assign.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/function_assign.py) for its SQL, query `pg_stat_statements` on production through the Supabase MCP (read-only), and run `EXPLAIN` (never `EXPLAIN ANALYZE` on writes) on the suspect statement. You'll know you found it when one statement's mean time is close to the timeout.
3. Fix it with the smallest change: query shape, an index in a new idempotent [`apps/brain/brain/sql/*.sql`](https://github.com/u2giants/theoracle/tree/main/apps/brain/brain/sql) file, or batching. Add or adjust a unit test in [`apps/brain/tests/test_functions.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/tests/test_functions.py). Run `uv run ruff check .` in `apps/brain` before pushing.
4. Open a PR to `main` and merge it once brain tests pass (no merge queue; `ai-gh pr merge --auto` is a no-op here).
5. Release per [`docs/deployment.md`](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md): claim the slot on #768, drain (`PUT /worker/drain`), wait for `running == 0` (deploy over stuck jobs only after a bounded wait, as earlier #768 releases did), pin `BRAIN_IMAGE_TAG` to the full merge SHA, deploy, check health, confirm the drain persisted, undrain, and post "Released". You'll know it worked when `GET /worker/drain` shows `draining: false` and jobs are running.
6. Live proof: a `function_assign` row in `cmap.job` reaches `state = 'done'`. Post counts only on #768, then delete this handoff file in a docs PR.

## 7. Constraints and gotchas in force

- One release at a time, through slot comments on #768. Always undrain, even when a release aborts.
- #768 posts use counts only, never people's names. Sign each post: `Posted by Claude chat (<session>, <purpose>) on <host>`.
- Never push to `main`; always use a branch and PR. Docs-only PRs may be self-merged.
- The Supabase MCP `supabase-oracle` is read-only. Production writes go through the session pooler secret (section 8), port 6543 when the session pooler is full.
- Use `ai-pr-wait <pr> --allow-unqueued` in the background to wait on CI. It gives up after 60 minutes, so re-read `gh pr checks` afterwards.

## 8. Access and environment

- 1Password vault `vibe_coding`, used only through `op_run` env references, never revealed:
  - Brain shared token: item `4lm6bpl7bc25lqne4meumwcd2a`, field `BRAIN_SHARED_TOKEN` (header `x-brain-token`).
  - Coolify deploy token: item `u3aqw63jqnkmnziip3gp5hwb5m`, field `credential`. Control plane `http://100.66.37.58:8000/api/v1` (tailnet).
  - Production DB session pooler: `op://vibe_coding/qcuyabwseaptvuzvtjejffi2ou/oracle_session_pooler`.
- `gh` is authenticated as `u2giants`.

## 9. Open questions and risks

- (2026-12-10) Why the brain container restarted by itself at about 11:09 AM EST is unknown. It may be memory pressure from long `read_source` jobs. Worth checking if it recurs.
- (2026-12-10) A real production merge has not yet exercised the new repointing. The first owner-approved merge after this should confirm that the kept entity's `entity_function` count is the union of both entities' counts.
