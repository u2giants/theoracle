---
summary: "Step 8.1 proof: opt-in proactive jobs (052 first part), admin feed, kill switches, spend caps, tests, deploy and production state (counts only)."
kind: proof
status: done
read-when: continuing plan_context_layer_and_messy_stream_brain.md Steps 8.2 or 9.1, turning a proactive job on, or checking what the admin feed shows
---

# Step 8.1 — opt-in proactive jobs: verification

Issue #768, plan `plan_context_layer_and_messy_stream_brain.md` Step 8.1. Counts only; no names or source text.

## Shipped

- Migration `apps/brain/brain/sql/052_proactive_and_usage_learnings.sql` (Step 8.1 part only; Step 8.2 appends below it): `cmap.proactive_job` and `cmap.proactive_run` exactly as the plan lists. Four jobs are seeded, all `enabled=false` and `delivery='admin_feed'`: `daily_stream_anomalies`, `role_change_gap_trigger`, `doctor_remediate` (cap $1.00) and `offboarding_handover_check`.
- Two small additions the jobs need:
  - `proactive_run.source_ids`: forgetting a source invalidates only the runs that cite it.
  - `contradiction.detected_at`: needed so "new in the last 24 hours" can be answered. Older rows stay empty and are never reported as new.
- Worker job `proactive_tick` (`apps/brain/brain/proactive.py`). It is queued every 30 minutes, but only while `BRAIN_PROACTIVE_JOBS_ENABLED=true`. A job runs only when its own row is also enabled.
- API: `GET /proactive/runs` (the admin feed) and `PUT /proactive/jobs/{key}`. Both are admin-only.
- Admin feed card on `/map/sources`, visible to admins only. Playwright screenshot: `apps/web/tests/__screenshots__/map/23-admin-feed.png`.

## Safety rules as built

- **Three locks:** the global switch, each job's own row, and `delivery`. No code path sends Teams messages. `teams_admin` is accepted by the schema, but this step delivers only to the admin feed.
- **Spend and time limits:** each run checks its cap (`max_usd_per_run`, at most $5 by schema) and stops after 30 minutes. A step that would go over is recorded as deferred and not queued.
- **Summary call:** `daily_stream_anomalies` makes at most one summary call, on the existing `reports` seat. All stored text is cleaned with `constitution.sanitize` before it reaches the prompt.
- **Doctor job:** `doctor_remediate` re-queues relations for sources with failed passages. It re-embeds only passages that are missing a vector (`reembed` with `missing_only`), never the whole library. Stalled connectors and unmapped people are only flagged.
- **Open questions:** role changes and departures become `open` rows in `cmap.open_question`, never messages.
- **Silence:** a run with zero findings is stored as `skipped` and never shown in the feed.

## Tests (gate)

`apps/brain/tests/test_proactive.py`: `test_proactive_respects_kill_switch_and_spend_cap`, `test_daily_stream_anomalies_records_feed_without_teams`, `test_role_change_queues_open_question_only`, `test_doctor_remediate_and_offboarding_handover`, `test_admin_feed_is_proactive_run_rows_only`, `test_zero_findings_is_skipped_and_silent`. Also green: `tests/test_prompts.py`, `tests/test_schema.py`, `tests/test_api_auth.py` (`test_proactive_routes_are_admin_only`). `pnpm lint` and `pnpm typecheck` are clean, and the map Playwright tests pass locally.

## Production

- PR #828, merge `f4223145a30be1aac49ffc344614838a72fadfe6`. CI run `46828137276`: brain tests and company map browser test green. Brain image run `46828149176` green.
- Released inside the Step 8.3 release: production runs brain image `64ef4215` (contains `f4223145`), Coolify deployment `j6fwhtmdyrhaaqjjmcgceduo`, health ok, undrained 2:23 AM EST.
- Production, read-only check 2026-12-02 2:24 AM EST: `cmap.proactive_job` has 4 jobs, 0 enabled, all `admin_feed`; `cmap.proactive_run` has 0 rows; 0 `proactive_tick` jobs ever queued (master switch `BRAIN_PROACTIVE_JOBS_ENABLED` is off); `contradiction.detected_at` exists; `GET /proactive/runs` answers 401 without an admin (was 404 before).
