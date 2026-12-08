---
issue: 768
status: OPEN
repo: u2giants/theoracle
---

# Oracle #768: submit the new idea-to-customer test questions, then the proofs that wait on approvals

Written 2026-12-08 about 5:10 PM EST by Claude Code session 768-tests on edge-dev4 at close-nested wrap-up. It continues `HANDOFF.d/2026-12-06T1955Z-edge-dev3-claude-768-test-questions-and-proofs.md` (https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-06T1955Z-edge-dev3-claude-768-test-questions-and-proofs.md). That file's goal, done-when and traps still apply. This file adds what changed on 2026-12-07 and 2026-12-08. Once you have read both, the older file can be retired under the successor-delete rule in AGENTS.md §3a.

## 0. Owner decisions (Albert only)

**Waiting on Albert.** The coordinator put both to him on 2026-12-08; confirm whether he has answered before asking again.
1. A change of the licensing department's approver to a new named person (who is named only in the private memory `oracle-eval-question-approvers` and the coordinator's private notes, never in the repo).
2. A $5 per-run spend cap on whole-corpus email/Teams intake runs.

**Settled 2026-12-08. Do not re-ask.** Exact words, from session 768-tests:
- "yes, switch sorting to flex". Email/Teams sorting runs on OpenAI flex (batch price, no batch queue). PR #1080.
- "raise fact-pulling above 8 slots if the database stays idle". Production now runs 16 reader workers. PR #1097.
- "move it to the cheapest provider (that works and is fast) on openrouter." GLM 5.3 Flash fact-pulling skips the Z.ai subscription and goes to OpenRouter `sort: price` (Relace today). PR #1090. A blind A/B on 40 chunks, judged by gpt-6-luna, scored Relace 25, Z.AI endpoint 14, 1 tie. Cost is about $0.00022 per chunk: up to ~$7 for the backlog, then up to ~$5.6/day. Counts: https://github.com/u2giants/theoracle/issues/768#issuecomment-7531587679 . The coordinator confirmed the spend is settled.
- Albert resized the Oracle database from micro to small and upgraded it to Postgres 17.12 on 2026-12-08, around 2:15 PM EST.

## 1. Goal

Replace the 45 eval (test) questions with the new per-department idea-to-customer set, already drafted. Get them approved by the named approvers. Then prove eval recall (#546), a real background Anthropic batch, and an authority-rule conflict.

## 2. Done-when

These are unchanged from the predecessor file, section 2:
- The new set is on https://oracle.designflow.app/map/eval, the old 45 are retired, counts are on #768, and Albert has been told the approver note can go out.
- At least 1 approved question is scored on https://github.com/u2giants/theoracle/issues/546 .
- A counts-only Anthropic batch note is merged under `docs/verification/`.
- An authority conflict is proven, or its blocker is recorded on #768.

## 3. Verified state (2026-12-08, 5:08 PM EST)

- **Question drafts:** 21 drafts are finished but NOT submitted. They are grounded in real email and Teams threads, sorted by department, and the production and logistics approver's questions are in Simplified Chinese. They live only in the coordinator's private shared-notes folder on edge-dev4: the file `768-question-drafts.json` (backup `768-question-drafts.bak-0410.json`), in the side-session-notes folder of coordinator session `local_7818738b-eee9-48f8-a95b-2d1413b7e8f6`. They are deliberately not in GitHub, because they quote business content. If that folder is unreachable, re-draft from the predecessor file's step 1 method.
- **Submission trigger not met.** Unread email/Teams sources (read_state not read/skipped) are 6,621 of 27,204, about 24%: extracting 1,776, queued 4,818, partial 5, failed 22. The share rose from 7.7% this morning because the flex sort turned more kept threads into sources. The target is under about 2%, with no batch older than 24 h.
- **The pipeline is now fast.** Measured live 4:25 to 4:35 PM EST:
  - Fact-pulling (`classify_extract`) is about 1,800 jobs/h, up from about 65/h in the morning.
  - Relace median is 6.3 s per call, with 2 failures in 1,463 calls.
  - The database is idle: 1 active query, 18 idle connections, max_connections 90.
  - Sorting on flex judged 4,107 threads in the last hour, with 0 flex errors.
  - Email verdicts: kept 28,484, dropped 7,487, pending 8,980. About 9,350 empty threads stay pending by design.
- **Live brain image:** `8c1a43c8`, released 4:25 PM EST. Production env: `BRAIN_MAIN_READERS=16`, `BRAIN_GLM_SUBSCRIPTION_ENABLED=false`, and `BRAIN_INTAKE_GATE_FLEX` at its default (true).
- **Shipped by this session on 2026-12-07/08, all merged:**
  - #1046: the gate limit counts only threads with text.
  - #1047 and #1048: never-ingested kept threads come first.
  - #1049: intake_ingest is a priority kind.
  - #1052: the gate saves batch-finished verdicts before the flex tail.
  - #1054: the gate candidate query has a 10-minute bound.
  - #1080: sorting runs on flex.
  - #1090: GLM can skip the subscription.
  - #1097: up to 16 readers.
- **Red tests on main, not this session's:** `test_constitution.py::test_lens_trace_on_early_paths[auto-shipment]` and `test_translation_sidecar.py::test_map_payload_includes_translations` fail since ce93c6ab (#1089, ClickUp content recovery). The coordinator routed them to another owner.
- **SubQ feedback entry not yet in GitHub.** A 4:05 AM EST 2026-12-08 entry for `evals/bakeoffs/subq-free-week.md` sits in the same private notes folder (`768-subq-feedback-pending.md`). Check whether `HANDOFF.d/2026-12-08T1835Z-edge-dev4-claude-subq-free-week-expiry.md` already covers it before adding it by PR. Counts only, no business text.
- **Anthropic batch, authority proof and OpenAI flex proof:** unchanged from the predecessor file, section 3. One new fact: production now makes real flex calls (intake sorting on `/v1/responses`, `service_tier=flex`). The flex proof is still `Blocked —` only for billing evidence, because no admin key with `api.usage.read` exists.

## 4. Remaining steps, in order

1. Re-measure unread email/Teams with this read-only query: `SELECT read_state, count(*) FROM cmap.source WHERE origin IN ('email','teams_chat') GROUP BY 1`. Use the session pooler DB URL from 1Password `vibe_coding` via `op_run`. Unread means everything except read and skipped. Under 2% means submit. Otherwise post the count on #768 and check again at the next meaningful transition; never poll.
2. Submit the 21 drafts with admin `POST /eval/drafts` (or `/eval/questions`, whichever https://github.com/u2giants/theoracle/blob/main/docs/verification/context-layer-step-5-5-eval-approvers.md names). Export the old 45 to the private notes, then retire them through the app's routes, never SQL. Use the `x-brain-token` from 1Password item "Oracle Brain shared token" plus the `x-user-id` of an active admin. Assign the new licensing approver only if Albert confirmed the change (section 0); otherwise keep the current one.
3. Tell Albert, in one short message, that the approver note can go out.
4. Then predecessor steps 2 to 5: #546 recall scoring, the Haiku batch note, the authority proof, and the flex status line.

## 5. Traps and learnings (new)

- Auto-merge does not block on brain tests, because checks are advisory. Merge only after `brain tests` passes, or after proving that the only failures are named pre-existing ones.
- Release procedure:
  1. Post "Taking the release slot" on #768.
  2. Check `GET /worker/drain` first; another session may be mid-release, as happened at 3:27 PM EST on 2026-12-08.
  3. Drain, pin `BRAIN_IMAGE_TAG`, set any env, then deploy through the Coolify API.
  4. Wait for `/health` ok and Coolify `running:healthy`, then undrain.
  5. Post "Released" on #768.
  Startup takes about 2 to 5 minutes now.
- Coolify lists each env key twice, once for preview and once for production. Read the non-preview value.
- The fact-pulling ceiling was never the database after the upgrade. It was the Z.ai subscription: 6 concurrent calls at about 52 s each, with the overflow waiting 45 s before falling to OpenRouter. Check `frontier flat` host latency in the logs before adding workers.
- `classify_extract` time is model latency, not the DB. Per-job run time averages about 70 s.
- Never quote a time without computing EST from the system clock. The Git Bash `TZ=` trick does not work on Windows; use UTC minus 5.

## 6. Source handoffs

- Continues https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-06T1955Z-edge-dev3-claude-768-test-questions-and-proofs.md (not edited by this session).

## 7. Windows notes

Secrets go only through the 1Password MCP `op_run` with `op://` references. Python scripts need `uv run --with httpx --with "psycopg[binary]"`.

## Next-session prompt

```
Repo: u2giants/theoracle (Albert Hazan's Oracle company brain). Fresh worktree off main; read AGENTS.md first.
Read HANDOFF.d/2026-12-08T2210Z-edge-dev4-claude-768-test-questions-and-pipeline-speed.md, then the older HANDOFF.d/2026-12-06T1955Z-edge-dev3-claude-768-test-questions-and-proofs.md it continues.
Issue: https://github.com/u2giants/theoracle/issues/768 (and #546).
Goal: submit the 21 drafted idea-to-customer test questions (private drafts, section 3) once unread email/Teams is under 2%, retire the old 45, tell Albert the approver note can go out; then #546 recall, the Haiku batch note and the authority proof.
First: re-measure unread email/Teams (read-only; section 4 step 1) and post the count on #768. Check whether Albert confirmed the licensing approver change and the $5/run intake cap. Never ask Albert for technical approvals; 120 words max, plain words, times in EST.
```
