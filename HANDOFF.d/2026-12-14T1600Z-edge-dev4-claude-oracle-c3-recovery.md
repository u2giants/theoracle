# Oracle C3 — historical recovery and combined baseline (handoff)

Issue: https://github.com/u2giants/theoracle/issues/768 · Plan: https://github.com/u2giants/theoracle/blob/main/plan_oracle_evidence_refactor.md (C3 STATUS row and C3 section)
Written 2026-12-14 11:00 AM EST by Claude session 53c7cc5a (edge-dev4). Coordinator: "Oracle evidence refactor — coordinator 2". Release owner: oracle-b1 sessions.

## 1. Goal
Close C3: a live reconciliation that includes recovery from the Dec 11–13 embedding outage, the ClickUp capture gaps and the A1 pre-window messages, then the remaining gates (health-panel backlog counts, rollback rehearsal, two clean collection cycles, C1/C2-dependent parts).

## 2. Done (verified live)
- Outage: only 39,200 `clickup_activity` chunks (by design) plus withdrawn sources are unembedded; 190 outage failures re-read, 0 failed.
- ClickUp attachments: 7,373 images skipped by owner ruling (no image/vision reading). 5,382 PDFs re-read native-text-only (PR #1602); skipped pages recorded in `cmap.source.read_notes`.
- ClickUp tasks: 42 missed tasks recovered; 22,592 captures, 0 uncaptured.
- `clickup_process` "lost synchronization": fixed by PR #1669 (no prepared statements inside the projection pipeline). Proof job 8683a5b4 done, no error, 6:46 AM EST Dec 14.
- History: PR #1610 adds backfill-only `history_days`; all 39 mailboxes re-read at 270 days (the 37 history jobs finished fast — not independently verified).
- A1 pre-window buckets (job 6d1d369b): ≤30d 170, ≤90d 45, ≤180d 16.

## 3. Open — exact next steps
1. A1 re-capture result. Job 8c1e8702 (kind `a1_graph_capture`, lane intake, payload = 138 ids + md5 9bf63886…) finished 7:24 AM EST in 6 min but its payload lacked `"private": true`, so nothing was written to `audit_private.job_results`; counts are only in the brain log line `a1_graph_capture {...}`. Either read that log, or (only after coordinator 2 or oracle-b1 says go) queue a copy of the payload with `"private": true` on lane intake. oracle-b1 needs: matched, matched_retracted_only, missing_in_window, missing_before_window, missing_per_conversation_match, held_under_other_key breakdown. Success = missing_before_window ≈ 0.
2. One paused `c3_clickup_pdf` job: requeue only on coordinator 2's word.
3. Health-panel backlog counts by stage, rollback rehearsal, two clean collection cycles, C1/C2-dependent parts (plan C3 section).

## 4. Rules that bit this session
- Queue no load without the coordinator's explicit go; read coordinator messages first.
- DB writes: transaction pooler port 6543 with prepare_threshold=None, never the 5432 session pooler. Reads via Supabase MCP.
- No blocking loop over ~2 minutes (peer messages wait for tool calls to end).
- Widening `cmap.intake_roster.backfill_days` also widens every delta pass — use `history_days` instead.
- Releases restart the brain; the restart sweep requeues running jobs about 3 minutes after boot. Ask the release owner before holding/releasing long jobs.

## 5. Tried and failed
- Roster widening to 270 days (queued 39 backfills; reverted).
- First capture attempts timed out on unindexed conversationId/message-id lookups (fixed by indexes 078/079, PR #1693).

## 6. Verification
`select state, finished_at from cmap.job where id='<job>'`; results in `audit_private.job_results` id `a1_graph_capture:<job>` only when private.

## 7. Files touched (merged)
PRs #1584, #1602, #1610, #1669, #1667 in u2giants/theoracle.

## 8. Retention
Delete this file once #768's C3 item is closed with the A1 counts recorded and the gates above verified.

## 9. Owner
Next C3 lead session, coordinated by coordinator 2.
