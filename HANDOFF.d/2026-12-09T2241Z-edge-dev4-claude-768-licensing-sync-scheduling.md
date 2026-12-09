---
issue: 768
status: OPEN
owner: claude session recursing-swartz-33fd13 (edge-dev4), #768 authority-rule ranking follow-on
---

# #768 — DesignFlow licensing tags are shipped but not yet applied: the 6-hourly sync is not being scheduled (2026-12-09)

## 0. ⚠️ Business decisions only the owner can make

None. Everything below is technical.

## 1. What this application is

Oracle (`u2giants/theoracle`) is POP Creations' company brain. The Python "brain" service (`apps/brain`, Coolify app `oracle-brain`) ingests company records into `cmap.*` tables in the Oracle Supabase database and answers questions (`POST /answer`). Albert ruled on 2026-12-02 that ERP (`order_history`) is authoritative for invoices, sales/production orders and shipments, and DesignFlow for design and licensing; those rulings live as 9 rows in `cmap.authority_rule` (Step 3.2).

## 2. What we set out to do, and why

Make the authority rules actually win conflicts in live answers. Done and proven (see §3). A side finding: the 3,035 live DesignFlow licensing chunks carried no function (business-area) tags, so any function-routed licensing question filtered them out before ranking. PR #1177 makes the licensing sync tag them. That tagging has not run yet in production.

## 3. Current state

- Merged and live (brain image `08e8346f`, released 5:18 PM EST; also in `cb47ce0c`, 5:34 PM EST):
  - [#1170](https://github.com/u2giants/theoracle/pull/1170): a `rag_only` chunk whose source satisfies a matching active authority rule ranks inside the process tier (`_fuse` in [answer.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/answer/answer.py)).
  - [#1177](https://github.com/u2giants/theoracle/pull/1177): `tag_licensing_function` in [designflow_licensing.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/extract/designflow_licensing.py) runs at the end of every `designflow_licensing_sync` and backfills all live licensing chunks/sources with the Licensing function.
  - [#1195](https://github.com/u2giants/theoracle/pull/1195): live proof recorded on the [proof page](https://github.com/u2giants/theoracle/blob/main/docs/verification/context-layer-step-3-2-authority-rules.md): ERP chunks ranked 29–38 before, 1–10 after; 1 ERP chunk cited.
- NOT done: at 5:41 PM EST, `designflow_licensing` live chunks = 3,035, tagged = 0. No `designflow_licensing_sync` job has been created since the last one finished 11:41 AM EST.

## 4. What did NOT work

Nothing was tried to force the sync. Hand-inserting a `cmap.job` row was deliberately not done (coordinator ruling: use the app's own path, no hand SQL). There is no admin API that enqueues an arbitrary job kind (checked `apps/brain/brain/api/*.py`; only `/jobs/retry-failed`).

## 5. Root causes and key findings

- In [worker.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/worker.py) (search `maybe_queue_designflow_licensing_sync`), the schedule check runs only when `job is None and main` — i.e. only when the main lane found nothing to claim. With ~10,500 queued main-lane jobs (5:06 PM EST), the main worker is never idle, so none of the scheduled syncs (directory, order history, DesignFlow journey/licensing, process mining) get queued. `PRIORITY_KINDS` would let the job jump the queue once it exists; the problem is that it never gets created.
- This likely also delays `order_history_sync` and `designflow_journey_sync`. Check their last `cmap.job` finish times.

## 6. Exact next steps

1. Confirm with read-only SQL: `select kind, max(finished_at), count(*) filter (where state in ('queued','running')) from cmap.job where kind like '%sync%' or kind = 'process_mining' group by 1;`
2. Fix the scheduler so schedule checks run on their own interval regardless of whether a job was claimed (e.g. move the `now - last_schedule_check >= SCHEDULE_CHECK_SECONDS` block out of the `job is None` branch, keeping the `main` lane condition). Add a test in `apps/brain/tests/` asserting that a busy main lane still queues a due sync. Small PR, merge after brain tests (known pre-existing failures on main at 5:00 PM EST: `test_answer.py::test_scoped_answer_excludes_other_functions`, `::test_followup_inherits_function`, `test_intake_ingest.py::test_sorting_spend_counts_against_the_same_run_cap`).
3. Release through the #768 slot (signed "Release slot claimed" / "Released" comments; procedure in [deployment.md](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md)).
4. Verify: a `designflow_licensing_sync` job finishes, then `designflow_licensing` live chunks tagged = live chunks (3,035 or current). Post counts on #768.

Done when: every live `designflow_licensing` chunk has a Licensing `chunk_function` row, and the scheduled syncs run every 6 hours under backlog.

## 7. Constraints and gotchas

- Counts only on GitHub; no business text.
- Releases go one at a time via the #768 slot; another session (768-stuck-jobs) has been doing releases; check the latest #768 comments before claiming.
- Long `relations` jobs (60+ minutes) keep drains from reaching running=0; recent releases deployed over them after ~10 minutes (180 s orphan requeue).

## 8. Access and environment

- Brain: `https://oracle-brain.designflow.app`; `x-brain-token` from 1Password `vibe_coding` item "Oracle Brain shared token - The Oracle (BRAIN_SHARED_TOKEN)", field `BRAIN_SHARED_TOKEN`, via `op_run` only.
- Coolify release token: item "Coolify API token - Oracle deploy - release sessions only (theoracle)"; app uuid `uge6pfm4qapktivto4981mtg`; API `https://coolify.designflow.app/api/v1` (send a curl-like User-Agent or Cloudflare returns 1010).
- Read-only SQL: Supabase MCP `supabase-oracle`.

## 9. Open questions and risks

- Whether other scheduled syncs are equally starved (likely; verify in step 1).
- Anthropic credit was low on 2026-12-09 (Albert asked to top up); answers work again since 5:30 PM EST with a new key.
