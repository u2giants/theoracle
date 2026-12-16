# C3 (#768) — history re-reads finishing, then A1 recapture and close-out

Owner on write: Claude session for plan step C3 (reports to "Oracle evidence refactor — coordinator 4").
Issue: https://github.com/u2giants/theoracle/issues/768

## 1. Goal
Finish plan step C3 of #768: every mailbox re-read for 270 days, then show
`missing_before_window` ≈ 0 by re-running the A1 capture, check the health
panel backlog, do a rollback rehearsal through the release owner, see two clean
collection cycles, and mark the C3 row ✅ with live evidence on #768.

## 2. Done (all merged to main and live)
- https://github.com/u2giants/theoracle/pull/1807 — a single HTTP 401 no longer stops
  email forever; `auth_expired` re-probes after 30 min. Proven: email fell to
  auth_expired at 11:07 PM EST Dec 15 and recovered unattended (healthy, last
  success 7:31 AM EST Dec 16).
- https://github.com/u2giants/theoracle/pull/1809 — a failed history read records why
  each partition failed (`failure_reasons` in the job error).
- https://github.com/u2giants/theoracle/pull/1810 — the 30-min email delta skips a mailbox while
  its history re-read is running (that overlap made every re-read fail with
  "mail inventory superseded by a concurrent collector").
  Code: https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/collect.py
- Re-reads finished DONE after the fix: 6d3184ec, ada723dc, 74c1ea0b, b118dd09, d27e39fa.

## 3. Still open (exact state 7:45 AM EST Dec 16)
- b5e2b393 re-queued 7:44 AM EST (failed earlier only because of the 11:07 PM 401).
- d2fa2454 and da677d4b are `failed` with error "skipped={'email': 'auth_expired'}".
  Re-queue each ONE AT A TIME after the previous finishes:
  `update cmap.job set state='queued', attempts=0, error=null where id::text like '<prefix>%' and state='failed'`.
- Then: A1 recapture, health panel, rollback rehearsal, two clean cycles, #768 update, plan row ✅.

## 4. How to check
`select left(id::text,8), state, attempts, error from cmap.job where payload->>'reason'='c3_history' order by started_at desc;`
(MCP Supabase read-only is fine). Done = all c3_history jobs `done`.

## 5. How to write
Production writes via 1Password op_run with env
`DB=op://vibe_coding/qcuyabwseaptvuzvtjejffi2ou/oracle_session_pooler`, replace `:5432/`
with `:6543/`, psycopg `prepare_threshold=None`, autocommit; run with `uv run python` from `apps/brain`.
Never scan on port 5432 (session pooler has 15 slots).

## 6. A1 recapture
Copy the payload of job 8c1e8702 with `"private": true`, lane `intake`, insert as a new
job; read `missing_before_window` from its result evidence; expect ≈ 0.

## 7. Tried and failed
- Coolify logs: the read-only observer token gets 403; Coolify keeps only 10k lines. Use the job error column.
- Running history reads while the delta ran: always failed (fixed by #1810).

## 8. Rules
Releases/drains only through the release owner session. Times in EST. No loops over 2 min.

## 9. Retention
Delete this file once #768's C3 row is ✅ with evidence.
