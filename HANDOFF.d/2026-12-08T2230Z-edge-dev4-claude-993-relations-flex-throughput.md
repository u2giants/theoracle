---
issue: 993
status: OPEN
repo: u2giants/theoracle
---

# Oracle #993: email/Teams relations on OpenAI flex land too slowly (bundles of up to 400 jobs)

Written 2026-12-08 5:30 PM EST on edge-dev4 (Windows) by the job-10 session, at close-nested wrap-up. Self-contained.

## 1. Goal and done-when

Goal: email/Teams thread relations ("who did what with whom" per message thread) must land steadily, minutes after a job starts, not hours.

Done when: for 60 minutes after the fix is live, `cmap.extraction` gains relations rows (stage `relations`, model not `-`) for at least 100 distinct sources, the relations queue shrinks, and the result is posted on https://github.com/u2giants/theoracle/issues/993 (then close it).

## 2. Owner decisions (settled, do not re-ask)

- 2026-12-04: non-time-sensitive work goes back to batch pricing.
- 2026-12-08 (relayed by coordinator, #768): OpenAI flex is billed at the batch rate; the sorting gate runs on flex. Thread relations now run on flex too (PR 1107).
- 2026-12-07 10:11 PM EST (Albert): the small map-tidying stages (resolve, process, reports, recommend, grade, contradictions) stay on live Luna calls. Do not move them.
- Albert added OpenAI credit 2026-12-07 9:46 PM EST. The key in use ends `q4A` (personal org, project key).

## 3. What shipped this session (all merged and live)

- https://github.com/u2giants/theoracle/pull/1005: relations jobs never finish `done` when every chunk fails or credit runs out (#992, closed).
- Coolify env: `BRAIN_RELATIONS_BATCH_ENABLED=true`, `BRAIN_RELATIONS_WORKERS=4` (prod + preview).
- https://github.com/u2giants/theoracle/pull/1065: remember sent OpenAI batches (`cmap.openai_batch_item`, migration `063_openai_batch_item.sql`) so restarts resume them. Proven: 452 requests resumed after the 2:29 PM EST restart.
- https://github.com/u2giants/theoracle/pull/1083: thread relations batch wait capped at 30 min, then flex salvage.
- https://github.com/u2giants/theoracle/pull/1094: the 30-min clock counts from the batch's OpenAI `created_at`, not the restart.
- https://github.com/u2giants/theoracle/pull/1107: thread relations run each of their three rounds on OpenAI flex (`run_flex`), flag `BRAIN_RELATIONS_FLEX` (default true). Live in image `eb626222` since 5:00 PM EST.
- popcre/shared-db#7499 closed: hetz ai-devops updated to 71a41617 and a live routing call proven.

## 4. Verified current state (5:29 PM EST, 2026-12-08)

- Brain image `eb626222`, healthy, up 30 min (no restart since release).
- Flex works: 395 flex calls in the last 10 minutes, 394 HTTP 200.
- Results DO land on flex: 81 relations rows for 5 threads since 5:00 PM EST, 5 jobs `done`; last row 5:09 PM EST.
- But: 1,158 relations jobs `running`, 405 `queued`. Results arrive only in big bursts.

## 5. Diagnosis (not yet fixed: scope freeze)

`handle_relations` in https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/extract/relations.py claims up to `MAX_COALESCED_MESSAGE_JOBS = 400` sibling jobs into one bundle (`_claim_sibling_message_jobs`), then runs three rounds over the whole bundle; nothing is written until a round set completes for the bundle. That made sense for one big batch; on flex each round is `run_flex` with `FLEX_CONCURRENCY = 8` (https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/llm_batch.py), about 40 calls a minute per worker, so a 400-job bundle takes hours and a release restart in between loses the bundle's in-memory progress (only finished jobs are saved).

## 6. Exact next action

Fresh branch from `main`. In `relations.py`, when `settings.brain_relations_flex` is on, coalesce far fewer jobs (for example 10 to 20 instead of 400; keep 400 for the batch path). Optionally raise flex concurrency for relations (watch OpenAI rate limits; the gate also uses flex). Add a test that the flex path claims at most the small limit. PR, wait for `brain tests` (note: `company map browser test` can be flaky), merge with `ai-gh pr merge <n> --squash`, then ask the session that holds the #768 release slot to ship it, or release via the Brain service procedure in https://github.com/u2giants/theoracle/blob/main/docs/deployment.md. Restarting orphans running jobs; the worker requeues them after 180 s (owner-approved).

Check with SQL (session pooler from 1Password `op://vibe_coding/qcuyabwseaptvuzvtjejffi2ou/oracle_session_pooler`):
`select count(distinct c.source_id) from cmap.extraction e join cmap.chunk c on c.id=e.chunk_id where e.stage='relations' and e.model<>'-' and e.created_at > '<release time UTC>';`

## 7. Traps

- Brain releases happen every 30 to 40 minutes from other sessions; any design that needs more than one uninterrupted 30-minute stretch will not finish.
- `brain tests` are not a required check, so `--auto` merges before they finish. Wait for them yourself.
- Relations tests that exercise the batch path must set `BRAIN_RELATIONS_FLEX=false` (see `tests/test_llm_batch.py`, `tests/test_relations.py`).
- Access from the Windows machine: `ssh vps2` (user ai on hetz) has a working 1Password service account (`op read`), `psql`; `ssh coolify` is root for `docker`. The local `op` and the 1Password MCP do not work on edge-dev4. Coolify API `http://100.66.37.58:8000/api/v1` (token `op://vibe_coding/u3aqw63jqnkmnziip3gp5hwb5m/credential`).
- Supabase session pooler caps clients at 15; keep `BRAIN_DB_POOL_SIZE` at 13.

## 8. Not in scope / done elsewhere

- Release slot and #768 work belong to the reading session.

## 9. Next-session prompt

```
Repo u2giants/theoracle. Read AGENTS.md, then HANDOFF.d/2026-12-08T2230Z-edge-dev4-claude-993-relations-flex-throughput.md on main.
Goal: email/Teams thread relations on OpenAI flex must land steadily (issue #993). Flex works but jobs are bundled up to 400 at a time, so results arrive hours apart.
Next: on a fresh branch from main, make the flex path in apps/brain/brain/extract/relations.py coalesce 10-20 jobs instead of 400 (keep 400 for batch), add a test, PR, wait for brain tests, merge, get it released, then prove at least 100 threads gain relations rows within 60 minutes and post that on #993 and close it. Never ask Albert technical questions; 120 words max, plain words, times in EST.
```
