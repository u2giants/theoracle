# HANDOFF — #768 job 8: reading, linking, chart citation, collection check (edge-dev4, Claude)

Written 5:07 PM EST 2026-12-08 by the Claude (Opus 5.5) session "#768 job 8 reading session" on edge-dev4. It was closed by the coordinator's close-nested request. Issue: https://github.com/u2giants/theoracle/issues/768

## 1. Goal

Job 8 of #768 has five parts:

1. Email/Teams read failures under 3%. Done and posted earlier.
2. Oracle cites the process-chart source `ab2351ec-d12e-44c1-ba0d-3c6c7e75ba8c` for "What happens after the PPS audit fails, and who reviews the audit?". The answer must name the reviewer role and describe the re-sampling loop.
3. The 24-hour collection check runs after 10:03 PM EST 2026-12-08 and posts PASS or FAIL on #768.
4. ClickUp proof page. Done (#1013).
5. Former ClickUp staff are credited by ROLE while the person's name is kept for drill-down. Owner words: "i would still record the person's name for when we want to drill down on an actual instance/occurrence. so don't throw that away. but for learning the process, look at role instead." Gina Salazar was the former Design Project Manager, Design department.

## 2. Current state (verified at 5:00 PM EST 2026-12-08)

- Brain image `eb626222` is live. Health was ok/db/graph at 5:00 PM EST. The release slot is free; my "Released" post: https://github.com/u2giants/theoracle/issues/768#issuecomment-7532612968
- The database was upgraded by Albert to Small compute and Postgres 17. The outage ran from 1:28 to 1:36 PM EST. Afterwards the pooler circuit breaker blocked logins until 1:39 PM EST.
- An IVFFlat index `cmap.entity_embedding_ivfflat_idx` (lists = 100) exists and is valid. It is recorded as https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/sql/063_entity_embedding_ivfflat.sql
- Process chart `ab2351ec`: 991 of 991 mentions are linked; there were 0 before. Corpus-wide unlinked mentions went from 1,095,025 to 1,010,042 by 1:14 PM EST.
- The audit question returns HTTP 200 in about 150 to 270 s, but it does NOT cite `ab2351ec` yet. See section 4.
- `BRAIN_MAIN_READERS` = 8. It was back from the temporary 3 at 2:31 PM EST.

## 3. Shipped this session (all merged and released)

- #1060: pooled connections set `ivfflat.probes = 10` and `ivfflat.iterative_scan = relaxed_order`; the linking shortlist is index-friendly.
- #1062 and #1068: `_select_entities` takes the nearest 200 entities first, then applies the floor and the live-source check. https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/answer/answer.py
- #1078: `project` (graph rebuild) is a priority job. It had waited 16 hours.
- #1082: a graph neighbour without an embedding scores 0. It was returning 500.
- #1100: two test-only fixes for #1089.
- Releases I ran via the #768 slot also carried #1065, #1080, #1083, #1085, #1094, #1096, #1102, #1106, #1107 and #1110.
- Admin data actions on production, through the brain's own admin endpoints:
  - `POST /sources/ab2351ec…/supersession/confirm` with `supersedes_source_id = b74375da-4232-45f9-83d7-beb9bd5bc7b0`, at 2:10 PM EST. It confirmed the system's own pending `auto_similarity` proposal. Both sources are readings of the same chart; `ab2351ec` has the swim lanes.
  - `PUT /sources/ab2351ec…/functions`, admin weights copied from the old chart: licensing, sampling and production-quality 1.0; sourcing 0.9; product-design 0.8; sales and logistics 0.7; executive 0.23; compliance 0.12.

## 4. Open tasks

### A. Chart citation (blocked on Albert)

- Diagnosis, from trace `8f061465-85ef-4646-82f0-ea8cc3322e99` via `GET /answer/traces/{id}`. The right entities are selected (PPS Audit, Review Audit and send to factory, If Audit: Fail). The graph holds `ab2351ec`'s edges, including Gina PERFORMS "Review Audit and send to factory" and the loop Re-sampling → PPS Audit. But the passage budget keeps 4 of 40 candidates. Three `ab2351ec` chunks (hit by vector and lexical) are dropped, and the authoritative walkthrough `b8e077bd` wins. `ab2351ec` is `standard` / `observed_practice`.
- The question is with Albert, through the coordinator: is the core item process chart POP's official intended process? Albert also said Jessica has revised the diagram. I asked him for the original Visio, draw.io or Lucidchart file, or a vector PDF.
- Next action:
  - If Albert says yes, call `PATCH`/`PUT` on the source authority endpoint in https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/api/sources.py (around L680–740) with `authority_tier = authoritative`, `source_role = ideal_policy`. It queues `project`, which is now priority. Then ask the question again: `POST /answer` with `{"question":"What happens after the PPS audit fails, and who reviews the audit?","mode":"auto"}`, using a client timeout of at least 900 s.
  - If Jessica's revised file arrives, ingest it as a new source and confirm it supersedes `ab2351ec`, the same way.
- Done when the answer cites `ab2351ec` (or Jessica's successor), names the reviewer role (Gina's lane = Design Project Manager), describes the fail → re-sampling → PPS Audit loop, and a proof is posted on #768.

### B. 24-hour collection check (due after 10:03 PM EST 2026-12-08)

- Run this read-only SQL on the Oracle database, then post PASS if `clean` is true, else FAIL with the counts, on #768:

```sql
WITH w AS (SELECT now() - interval '24 hours' AS s, now() AS e),
jobs AS (
  SELECT count(*) FILTER (WHERE payload->>'mode' = 'delta' AND state = 'done') AS delta_done,
         count(*) FILTER (WHERE state = 'failed') AS failed,
         count(*) FILTER (WHERE state = 'running' AND started_at < now() - interval '30 minutes') AS stuck,
         max(finished_at) FILTER (WHERE payload->>'mode' = 'delta' AND state = 'done') AS last_delta
  FROM cmap.job, w WHERE kind = 'intake_collect' AND created_at BETWEEN w.s AND w.e),
parts AS (
  SELECT count(*) AS expected,
         count(*) FILTER (WHERE cs.cursor ? r.employee_id::text) AS with_watermark,
         count(*) FILTER (WHERE (cs.cursor->>r.employee_id::text)::timestamptz < now() - interval '2 hours'
                          AND cs.status NOT IN ('paused','auth_expired')) AS lagging
  FROM cmap.intake_roster r JOIN cmap.connector_state cs ON cs.origin = ANY(r.origins)
  WHERE r.active AND r.backfill_done_at IS NOT NULL),
conn AS (
  SELECT count(*) FILTER (WHERE status IN ('healthy','rate_limited') AND (last_success_at IS NULL OR last_success_at < now() - interval '2 hours')) AS silent_stalls,
         string_agg(origin || '=' || status, ' ' ORDER BY origin) AS statuses
  FROM cmap.connector_state)
SELECT jobs.*, parts.*, conn.*,
  (jobs.delta_done >= 40 AND jobs.failed = 0 AND jobs.stuck = 0 AND conn.silent_stalls = 0
   AND parts.expected > 0 AND parts.with_watermark = parts.expected AND parts.lagging = 0) AS clean
FROM jobs, parts, conn;
```

- Connection: the Oracle session pooler, 1Password `vibe_coding` item `qcuyabwseaptvuzvtjejffi2ou`, field `oracle_session_pooler`. Never print it.
- Done when PASS or FAIL is posted on #768 with the row's counts. Many restarts happened today (7:08, 8:51 and 10:24 AM; 12:36, 1:45, 2:04, 2:31, 2:44, 3:09, 3:55, 4:11, 4:25 and 5:00 PM EST), so `failed` or `stuck` may be non-zero. Report it as measured; do not excuse it.

### C. ClickUp role roll-up proof (task 5): verify first, it may already be done

- Run the actors-only refresh: `POST /intake/clickup/process-project` with `{"actors_only": true, "limit": 200, "after": <next_after>}`, paging until `next_after` is null. Use admin headers `x-brain-token` (1Password `vibe_coding` item `4lm6bpl7bc25lqne4meumwcd2a`, field `BRAIN_SHARED_TOKEN`) and `x-user-id` = an admin user id. The `oracle-stages-licensing` session may already have re-projected; check #768 posts after 1:37 PM EST ("Gap 3 done") before rerunning.
- Then count: `select count(*) events, count(*) filter (where actor_person_entity_id is not null) person, count(*) filter (where actor_role_entity_id is not null) role, count(distinct actor_role_entity_id) roles from cmap.process_event where origin='clickup' and retracted_at is null`.
- Confirm that Gina Salazar's events carry the "Design Project Manager" role and keep her person id.
- Post counts only on #768: no names tied to records.
- Still open with Albert: roles for former staff who have none.

### D. Re-measure email/Teams read-failure rate

Step 1 was under 3% earlier. Re-measure after today's releases and post the rate on #768. This is optional, but it was in the original plan.

## 5. What was tried and failed

- HNSW on `cmap.entity.embedding` was not buildable on the old 1 GB database: a shared-memory error in parallel, and serial stalled at about 33k of 66.7k tuples. It was abandoned for IVFFlat. Small compute may now allow HNSW; it was not retried.
- CREATE INDEX CONCURRENTLY waits on old snapshots, such as long ClickUp reads. It finished after about 22 minutes.
- Confirming the supersession alone made the answer worse: the old chart's edges left, and the new chart's edges were not yet in the stale graph. That is what exposed the 16-hour `project` wait.

## 6. Release procedure (#768 slot)

1. Post "Taking the release slot" on #768.
2. `PUT /worker/drain` `{"draining":true,"reason":…}`.
3. Coolify: `PATCH /applications/uge6pfm4qapktivto4981mtg/envs` with `{"key":"BRAIN_IMAGE_TAG","value":<full sha of a main commit with a successful "Brain image" run>,"is_preview":false}`, then `POST /deploy?uuid=uge6pfm4qapktivto4981mtg`.
4. Poll `GET /deployments/{uuid}` (the top-level `status`) until finished, and `/health` until `db:true`.
5. Undrain, then post "Released".
6. Coolify token: 1Password `vibe_coding` item `u3aqw63jqnkmnziip3gp5hwb5m`.
7. Every EST time comes from the system clock (UTC − 5). Two posts today had future times and were corrected.

## 7. Risks

- Answers take about 2.5 to 4.5 minutes; the web client timeout may be shorter. Not checked.
- Two migration files are numbered 063 (`063_entity_embedding_ivfflat.sql`, `063_openai_batch_item.sql`). Both are idempotent and apply in name order, so this is harmless.

## 8. Not done and not started (scope freeze)

Nothing new came up during wrap-up.

## 9. Successor rule

Delete this file when A, B and C are posted on #768 and #768 job 8 is closed out by the coordinator.
