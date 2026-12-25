---
summary: "Ten new performance fixes (#2663 to #2672) from the 2026-12-25 performance review are planned and ready for a coordinator to run with individual helpers."
kind: handoff
status: OPEN
read-when: "Coordinating or implementing any of the 2026-12-25 performance fixes in issues 2663 to 2672."
issue: 2672
owner: antigravity/perf-review-2026-12-25-coordinator
---

# Performance fixes (2026-12-25): coordinate one helper per issue (#2663 to #2672)

Written December 25, 2026, at 4:18 PM EST, on `edge-dev`. The `issue:` above ([`#2672`](https://github.com/u2giants/theoracle/issues/2672)) is the final serialized issue in the main Brain API lane; this handoff is finished **only** when all ten performance issues ([`#2663`](https://github.com/u2giants/theoracle/issues/2663)–[`#2672`](https://github.com/u2giants/theoracle/issues/2672)) are closed with verified live proof.

## 0. ⚠️ BUSINESS DECISIONS ONLY THE OWNER CAN MAKE

None — nothing in this workstream needs the owner before it starts. (Sweep completed across §§1–9: zero items require owner approval or business rulings.)

**Already settled — do NOT re-ask:**
- **Coordinator + individual helpers authorized (Albert, December 25, 2026):** *"give me a prompt for a new session to act as coordinator and have individual helpers fix each"*.
- **Oracle downtime / releases (Albert, December 22, 2026):** *"Oracle is not a production system. You can take it down whenever you want."* Take Brain offline briefly for an ordinary Coolify release whenever ready without asking.
- **Exhausted direct AI credit is normal (Albert, December 15, 2026):** Direct accounts route to Straitly when credit runs out; never ask Albert to top up or pay for an API.
- **Quality before price (Albert, December 8, 2026):** *"Don't use anything just because it's cheaper, if it's not of at least the same or higher quality output."* Do not degrade OCR accuracy (`--psm 11`), meeting fluff-cleaning chunk size (`LINES_PER_CALL = 10`), or privacy redaction guarantees to gain speed.
- **Advisory reviews & AI merges (owner rulings, October 29 & December 23, 2026):** AI reviews are advice only and never block merge; the AI merges green PRs itself using plain `gh pr merge` (never `--admin` or `--squash`).
- **Lean required checks (owner ruling, October 30, 2026):** Only checks preventing production-data damage or secret/privacy leaks may block merges.
- **Email sign-in ([`#981`](https://github.com/u2giants/theoracle/issues/981)):** Parked last and out of scope.

## 1. What this application is

The Oracle is POP Creations' internal Company Map: it ingests company email, Teams chats, ClickUp tasks, meeting transcripts, and order records into a map of how the business works, and answers employee questions with verbatim quoted source evidence. Repository: [u2giants/theoracle](https://github.com/u2giants/theoracle) (**public** repo, default branch `main`).

- **Web app:** [`apps/web`](https://github.com/u2giants/theoracle/tree/main/apps/web) — Next.js 16 on Vercel (`https://oracle.designflow.app`). Auto-deploys on every merge to `main`.
- **Brain service:** [`apps/brain`](https://github.com/u2giants/theoracle/tree/main/apps/brain) — Python 3.12 FastAPI service and multi-lane background workers on Coolify (`oracle-brain`, `https://oracle-brain.designflow.app/health`). Merging to `main` builds a container image; deploying it live is a separate Brain release following [`docs/agents/13-deployment.md`](https://github.com/u2giants/theoracle/blob/main/docs/agents/13-deployment.md).
- **Database:** Supabase Postgres. Schema `cmap` belongs exclusively to Oracle ([`apps/brain/brain/sql`](https://github.com/u2giants/theoracle/tree/main/apps/brain/brain/sql)); five live `public` identity tables belong to [`packages/db`](https://github.com/u2giants/theoracle/tree/main/packages/db).
- **Graph copy:** FalkorDB holds a rebuildable copy of the map.

## 2. What we set out to do this session, and why

Albert asked for a full performance engineering review of `u2giants/theoracle` across seven categories — inefficient algorithms/data structures, unnecessary loops/N+1 queries/repeated work, memory leaks/excessive allocations, blocking operations in async/pooled contexts, missing caching, large payloads/inefficient serialization, and database query problems — and to file a standalone `implementation-plan-writer` plan as a GitHub issue for each finding.

We audited [`origin/main` at `70906371`](https://github.com/u2giants/theoracle/commit/709063711ac52eb5bf75b01f3eff01c93b5381a4), deduplicated against all 30 existing open performance issues from December 24 ([`#2278`](https://github.com/u2giants/theoracle/issues/2278)–[`#2307`](https://github.com/u2giants/theoracle/issues/2307)) and [`docs/agents/11-intentional-quirks.md`](https://github.com/u2giants/theoracle/blob/main/docs/agents/11-intentional-quirks.md), audited all 174 SQL migrations, and filed ten verified, self-audited 13-section implementation-plan issues ([`#2663`](https://github.com/u2giants/theoracle/issues/2663)–[`#2672`](https://github.com/u2giants/theoracle/issues/2672)).

The next session acts strictly as **coordinator**: it checks active PRs and sibling coordinators, dispatches one helper per issue across non-overlapping file lanes, enforces serialization on shared files and SQL migration numbers, coordinates Brain releases on [`#768`](https://github.com/u2giants/theoracle/issues/768), independently verifies merged diffs and live proof, and closes each issue. It does not edit code itself.

## 3. Current state — what is true right now

All ten issues ([`#2663`](https://github.com/u2giants/theoracle/issues/2663)–[`#2672`](https://github.com/u2giants/theoracle/issues/2672)) are filed, verified complete (every required section, `STATUS` table, `lead-only`/`helper-ok` tags, Adversarial Cases on trust-boundary issues `#2663`/`#2664`/`#2671`, Self-audit, Lead launch prompt, and GitHub signature), and `OPEN`. **Zero fixes have started: no code branch, PR, Brain release, or DB claim exists for any of `#2663`–`#2672`.**

### Wave & Lane Schedule (strictly file-disjoint within each active wave)

| Wave | Lane | Priority | Issue | What it fixes | Files touched | Start condition / sibling overlap |
|---|---|---|---|---|---|---|
| 1 | D | High | [`#2667`](https://github.com/u2giants/theoracle/issues/2667) | Stop serializing every node's coordinates to `data-node-pos` on every `requestAnimationFrame` and remove up to 7,000 hidden overlay buttons | [`community-graph.tsx`](https://github.com/u2giants/theoracle/blob/main/apps/web/app/map/_components/community-graph.tsx) | **Start immediately** — zero overlap with all open PRs and sibling issues. |
| 1 | E | Medium | [`#2670`](https://github.com/u2giants/theoracle/issues/2670) | Bounded parallel meeting fluff-cleaning + reuse one persistent Anthropic batch `httpx` client/worker instead of spawning thread+loop+TLS per call | [`meetings/clean.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/meetings/clean.py), [`meetings/sweep.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/meetings/sweep.py), [`anthropic_batch.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/anthropic_batch.py) | **Start Wave 1** — zero open PR overlap; check open PRs for [`#2644`](https://github.com/u2giants/theoracle/issues/2644), [`#2647`](https://github.com/u2giants/theoracle/issues/2647), [`#2655`](https://github.com/u2giants/theoracle/issues/2655) first. |
| 1 | F | Medium | [`#2671`](https://github.com/u2giants/theoracle/issues/2671) | Stream picture secret screening tile-by-tile, merge two Tesseract passes per tile, and kill running OCR subprocesses immediately on hit | [`picture_secrets.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/read/picture_secrets.py) | **Start Wave 1** — zero open PR overlap; check [`#2646`](https://github.com/u2giants/theoracle/issues/2646), [`#2655`](https://github.com/u2giants/theoracle/issues/2655), [`#2660`](https://github.com/u2giants/theoracle/issues/2660) first. |
| 1 | B | High | [`#2664`](https://github.com/u2giants/theoracle/issues/2664) | Release Postgres connection and global intake lock before 120s AI calls in password & private-talk checks | [`private_talk.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/private_talk.py), [`passwords.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/passwords.py), [`ingest.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/ingest.py), [`read/pipeline.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/read/pipeline.py), [`test_pool_release_before_model.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/tests/test_pool_release_before_model.py) | **Start Wave 1** — zero open PR overlap; check [`#2286`](https://github.com/u2giants/theoracle/issues/2286), [`#2646`](https://github.com/u2giants/theoracle/issues/2646), [`#2647`](https://github.com/u2giants/theoracle/issues/2647), [`#2651`](https://github.com/u2giants/theoracle/issues/2651). Serialize before `#2668`. |
| 1 | C | High | [`#2665`](https://github.com/u2giants/theoracle/issues/2665) | Extend `db.py` `_CONCURRENT_INDEX` for `DROP INDEX CONCURRENTLY`; drop dead 4 GB entity HNSW index & redundant mention/mail indexes | [`db.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/db.py), [`resolve.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/resolve/resolve.py), new `apps/brain/brain/sql/<next>_*.sql`, optional [`15_employee_identities.sql`](https://github.com/u2giants/theoracle/blob/main/packages/db/migrations/sql/15_employee_identities.sql) | **Start Wave 1** — claim next unique `cmap` SQL number (>= `160`, check open PRs); check [`#2647`](https://github.com/u2giants/theoracle/issues/2647), [`#2651`](https://github.com/u2giants/theoracle/issues/2651), [`#2653`](https://github.com/u2giants/theoracle/issues/2653), [`#2301`](https://github.com/u2giants/theoracle/issues/2301). Serialize before `#2669` (`db.py`) and `#2666` (SQL numbering). |
| 1 | A | High | [`#2663`](https://github.com/u2giants/theoracle/issues/2663) | Skip JSON re-parse/re-serialize on `MailPrivacyMiddleware` fast paths and pre-filter non-source IDs before `withheld_ids()` SQL | [`mail_privacy.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/mail_privacy.py) | **Start Wave 1 after checking [`#2654`](https://github.com/u2giants/theoracle/issues/2654)** (which converts `MailPrivacyMiddleware` to pure ASGI in `mail_privacy.py`). Never run `#2663` and `#2654` in parallel. Serialize `#2663` before `#2666`. |
| 2 | B | Medium | [`#2668`](https://github.com/u2giants/theoracle/issues/2668) | Release Postgres pool across ClickUp API waits in reply/restore jobs and add SQL `LIMIT` to comment scans | [`clickup_replies.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/clickup_replies.py), [`clickup_restore.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/clickup_restore.py), [`test_pool_release_before_model.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/tests/test_pool_release_before_model.py) | **Wait for PR [`#2637`](https://github.com/u2giants/theoracle/pull/2637)** (`clickup_replies.py`) and `#2664` (`test_pool_release_before_model.py`). |
| 2 | C | Medium | [`#2669`](https://github.com/u2giants/theoracle/issues/2669) | Fix FalkorDB pool leak on every `/health` check (`check_graph`) and add double-checked lock to `db.get_pool()` | [`main.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/main.py), [`db.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/db.py) | **After `#2665`** (`db.py`). **Check [`#2651`](https://github.com/u2giants/theoracle/issues/2651) first:** `#2651` also covers `db.get_pool()` startup locking — if `#2651` already landed it, `#2669` fixes `main.py:check_graph` and verifies the `db.get_pool()` lock test without duplicating code. |
| 2 | A | High | [`#2666`](https://github.com/u2giants/theoracle/issues/2666) | Load only one department's process flows on department pages; add concurrent indexes for title/event/decision lookups | [`api/map.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/api/map.py), [`flow_understanding.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/flow_understanding.py), [`learnings.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/learnings.py), [`api/entities.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/api/entities.py), new `apps/brain/brain/sql/<next>_*.sql` (and `mail_privacy.py` only if live titles > 2,000 bytes) | **After `#2663` and `#2665`.** Check [`#2289`](https://github.com/u2giants/theoracle/issues/2289), [`#2290`](https://github.com/u2giants/theoracle/issues/2290), [`#2645`](https://github.com/u2giants/theoracle/issues/2645), [`#2648`](https://github.com/u2giants/theoracle/issues/2648). Serialize before `#2672` (`api/map.py`). |
| 3 | A | Medium | [`#2672`](https://github.com/u2giants/theoracle/issues/2672) | Debounce + abort entity-picker search on keystrokes; optimize `/map/search`; batch citation source lookups in `_finalize_citations` | [`entity-admin.tsx`](https://github.com/u2giants/theoracle/blob/main/apps/web/app/map/_components/entity-admin.tsx), [`brain.ts`](https://github.com/u2giants/theoracle/blob/main/apps/web/app/map/_components/brain.ts), [`brain-request.ts`](https://github.com/u2giants/theoracle/blob/main/apps/web/lib/brain-request.ts), [`api/map.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/api/map.py), [`answer/answer.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/answer/answer.py) | **After `#2666`** (`api/map.py`) and **PR [`#2604`](https://github.com/u2giants/theoracle/pull/2604)** (`answer/answer.py`). **Check [`#2658`](https://github.com/u2giants/theoracle/issues/2658) first** (`AbortSignal` through `brain-request.ts`/`brain.ts`/`entity-admin.tsx`) so `#2672` reuses its signature rather than conflicting. |

**Commit / push / deploy status of this session:**
- Application code changed: **none** (read-only performance review + 10 GitHub issues + this handoff PR).
- Commit audited: [`70906371`](https://github.com/u2giants/theoracle/commit/709063711ac52eb5bf75b01f3eff01c93b5381a4). `origin/main` at handoff branch creation: [`d624fdbf`](https://github.com/u2giants/theoracle/commit/d624fdbf815d53424e9a71c7020cfd739394d034).
- Handoff branch: `docs/perf-review-2026-12-25-coordinator-handoff` — PR opened and merged to `main` during wrap-up; canonical URL once merged: [`HANDOFF.d/2026-12-25T2118Z-edge-dev-antigravity-perf-review-2026-12-25-coordinator.md`](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-25T2118Z-edge-dev-antigravity-perf-review-2026-12-25-coordinator.md).

## 4. Everything we tried that did NOT work

- **Inspecting the initial local checkout before syncing:** The worktree started at `793d2a74` (726+ commits behind `origin/main`). We caught this immediately and audited `origin/main` directly at `70906371` rather than filing stale findings. Every helper MUST branch from fresh `origin/main`.
- **Candidates verified as non-bugs or intentional quirks (do NOT let helpers "fix" these):**
  - `_trace_futures` in Brain is already bounded to the last 50 items (`[:-50]`) — not a memory leak.
  - `cmap.source_parent_link(source_id)` is already the leading column of its `UNIQUE` constraint — no duplicate index needed.
  - [`apps/brain/brain/graph/project.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/graph/project.py) `_client()` already reuses its FalkorDB client — only [`main.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/main.py) `check_graph` leaks a fresh `FalkorDB(...)` connection pool on every `/health` hit (`#2669`).
  - `mention_chunk_idx` and `entity_name_scan_idx` ARE actively used by queries — `#2665` must NOT drop them.
  - `LINES_PER_CALL = 10` in [`meetings/clean.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/meetings/clean.py) and `--psm 11` in [`picture_secrets.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/read/picture_secrets.py) protect recall/safety — keep them intact (`#2670`, `#2671`).
  - `MailPrivacyMiddleware` fail-closed semantics are a hard privacy boundary — `#2663` must never skip redaction for responses containing real source UUIDs or fail open on parse errors.
- **Deduplicating against 30 existing open performance issues:** Cross-checked [`#2278`](https://github.com/u2giants/theoracle/issues/2278)–[`#2307`](https://github.com/u2giants/theoracle/issues/2307) so none of `#2663`–`#2672` duplicate them. Helpers must still check whether any `#2278`–`#2307` PR touches neighboring lines in `ingest.py`, `api/map.py`, or `resolve.py`.
- **`DROP INDEX CONCURRENTLY` inside `db.py:run_sql()`:** Postgres refuses `DROP INDEX CONCURRENTLY` inside a transaction block. Currently `db.py` `_CONCURRENT_INDEX` only triggers autocommit for `CREATE [UNIQUE] INDEX CONCURRENTLY`. `#2665` MUST update `_CONCURRENT_INDEX` in [`db.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/db.py) before its SQL migration runs.
- **Windows shell traps (avoided):** Do not pass multi-KB GitHub bodies inline on the command line (use `--body-file`); do not use `\"` inside double-quoted `python -c` in PowerShell (pipe single-quoted here-strings); do not assume `ai-gh-signature` is on bare PowerShell PATH if using a non-profile shell; run full Brain pytest via PR CI ([`brain-ci.yml`](https://github.com/u2giants/theoracle/blob/main/.github/workflows/brain-ci.yml)) when local Postgres/FalkorDB is absent.

## 5. Root causes and key findings

All code references below point to audited commit [`70906371`](https://github.com/u2giants/theoracle/commit/709063711ac52eb5bf75b01f3eff01c93b5381a4). Helpers must locate code by **symbol name**, not line number, because `main` advances rapidly.

- **`#2663` (High):** [`apps/brain/brain/mail_privacy.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/mail_privacy.py) re-parses and re-serializes every JSON Brain API response even on non-source payloads, and graph endpoints feed thousands of non-source IDs into `withheld_ids()`.
- **`#2664` (High):** [`intake/private_talk.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/intake/private_talk.py), [`intake/passwords.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/intake/passwords.py), [`intake/ingest.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/intake/ingest.py), and [`read/pipeline.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/read/pipeline.py) hold Postgres connections and the global intake lock across 120-second AI calls.
- **`#2665` (High):** [`resolve/resolve.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/resolve/resolve.py) (`_shortlist`) never queries the ~4 GB entity HNSW index (`063`), and redundant mention/mail indexes (`002`, `067`) inflate write cost and evict working set from Postgres shared buffers; [`db.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/db.py) needs `_CONCURRENT_INDEX` extended for concurrent drops.
- **`#2666` (High):** [`api/map.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/api/map.py) + [`flow_understanding.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/flow_understanding.py) load every company process flow when opening one department page, and title/event/decision lookups in [`learnings.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/learnings.py) and [`api/entities.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/api/entities.py) lack supporting indexes.
- **`#2667` (High):** [`community-graph.tsx`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/web/app/map/_components/community-graph.tsx) serializes every node's coordinates into a DOM `data-node-pos` attribute on every animation frame and mounts up to 7,000 hidden buttons.
- **`#2668` (Medium):** [`clickup_replies.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/intake/clickup_replies.py) and [`clickup_restore.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/intake/clickup_restore.py) hold Postgres connections across minutes of ClickUp API waits and fetch unbounded comment lists without SQL `LIMIT`.
- **`#2669` (Medium):** [`main.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/main.py) (`check_graph`) instantiates a fresh FalkorDB client/pool on every `/health` check without closing it, and [`db.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/db.py) (`get_pool`) has a cold-start check-then-create race.
- **`#2670` (Medium):** [`meetings/clean.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/meetings/clean.py) + [`meetings/sweep.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/meetings/sweep.py) issue up to 1,000 sequential AI requests per sweep, and [`anthropic_batch.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/anthropic_batch.py) creates a fresh thread, asyncio loop, and TLS client per call.
- **`#2671` (Medium):** [`picture_secrets.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/read/picture_secrets.py) buffers all PNG tiles in memory, runs two Tesseract passes per tile, and waits for running OCR subprocesses after already detecting a secret.
- **`#2672` (Medium):** [`entity-admin.tsx`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/web/app/map/_components/entity-admin.tsx) + [`brain.ts`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/web/app/map/_components/brain.ts) + [`brain-request.ts`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/web/lib/brain-request.ts) fire un-debounced, un-cancelled full-table searches on every keystroke (`api/map.py:search`), and [`answer/answer.py`](https://github.com/u2giants/theoracle/blob/709063711ac52eb5bf75b01f3eff01c93b5381a4/apps/brain/brain/answer/answer.py) (`_finalize_citations`) queries citation sources one by one.

**Live repo state verified December 25, 2026 (~4:15 PM EST):**
- **Live Brain release (from [`#768`](https://github.com/u2giants/theoracle/issues/768)):** commit `bb59072f9a9465956f77e59048ceec1508488124` (live since 2:19 PM EST Dec 25). `#2608` (`1b14c6c0`) queued a Coolify compose update (`oracle-brain-logs` volume) for the next ordinary Brain release.
- **Highest `cmap` SQL migration on `main`:** [`159_mention_vacuum_updates.sql`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/sql/159_mention_vacuum_updates.sql) -> **next free number is `160`** (re-verify against `main` AND open PRs before authoring `#2665` or `#2666`).
- **Overlapping open PRs at wrap-up:**
  - PR [`#2637`](https://github.com/u2giants/theoracle/pull/2637) touches `apps/brain/brain/intake/clickup_replies.py` -> gates `#2668`.
  - PR [`#2604`](https://github.com/u2giants/theoracle/pull/2604) touches `apps/brain/brain/answer/answer.py` -> gates `#2672`.
- **Active sibling coordinators on `main`:** Architecture 2026-12-25 ([`HANDOFF.d/2026-12-25T2110Z-edge-dev-antigravity-architecture-2026-12-25-coordinator.md`](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-25T2110Z-edge-dev-antigravity-architecture-2026-12-25-coordinator.md), `#2650`), Best Practices 2026-12-25 ([`#2662`](https://github.com/u2giants/theoracle/issues/2662), notably `#2651`, `#2654`, `#2658`, `#2660`), Architecture Dec 24 ([`#2270`](https://github.com/u2giants/theoracle/issues/2270)), Maintainability ([`#2107`](https://github.com/u2giants/theoracle/issues/2107)), and Performance Dec 24 ([`#2278`](https://github.com/u2giants/theoracle/issues/2278)–[`#2307`](https://github.com/u2giants/theoracle/issues/2307)).

## 6. Exact next steps

1. **Refresh live state before dispatching any helper.**
   Check `gh pr list --repo u2giants/theoracle --state open --json number,title,headRefName,files`, check open/closed state of `#2663`–`#2672`, `#2651`, `#2654`, `#2658`, `#2637`, `#2604`, and inspect the latest `apps/brain/brain/sql/*.sql` number plus recent comments on [`#768`](https://github.com/u2giants/theoracle/issues/768).
   *You'll know it worked when* you have a verified file-lock map showing zero overlap between every Wave 1 helper you are about to launch and every currently open PR.

2. **Dispatch Wave 1 helpers in parallel (one isolated worktree per helper, strictly file-disjoint).**
   Launch individual helpers for:
   - [`#2667`](https://github.com/u2giants/theoracle/issues/2667) (Lane D — Web graph, zero overlap)
   - [`#2670`](https://github.com/u2giants/theoracle/issues/2670) (Lane E — Meetings + Anthropic batch, verify no active PR on `meetings/clean.py`/`sweep.py`/`anthropic_batch.py`)
   - [`#2671`](https://github.com/u2giants/theoracle/issues/2671) (Lane F — Picture secrets OCR, verify no active PR on `picture_secrets.py`)
   - [`#2664`](https://github.com/u2giants/theoracle/issues/2664) (Lane B — Intake pool/lock release, verify no active PR on `private_talk.py`/`passwords.py`/`ingest.py`/`read/pipeline.py`)
   - [`#2665`](https://github.com/u2giants/theoracle/issues/2665) (Lane C — DB index cleanup + `db.py` concurrent drop, assign its exact unique SQL number >= `160` and verify no active PR on `db.py`/`resolve.py`)
   - [`#2663`](https://github.com/u2giants/theoracle/issues/2663) (Lane A — `mail_privacy.py`, ONLY if no active PR for [`#2654`](https://github.com/u2giants/theoracle/issues/2654) is editing `mail_privacy.py`; if `#2654` is active, wait for `#2654` to merge first)
   Use the **Helper Brief** template below for each helper.
   *You'll know it worked when* each helper has its own worktree/branch off `origin/main` and zero two helpers share a file.

3. **Review, verify, and merge each Wave 1 PR as it returns.**
   For every PR a helper opens: inspect the actual diff against the issue's acceptance criteria and adversarial cases, confirm all CI checks (both required `brain tests` and advisory checks) are green, and merge with plain `gh pr merge` (never `--admin` or `--squash`). Keep a live checklist of which Brain commits still need a Coolify release.
   *You'll know it worked when* the PR shows `MERGED` on GitHub and its diff matches the issue plan with zero unrelated edits.

4. **Dispatch Wave 2 helpers once their exact predecessors merge.**
   - Launch [`#2668`](https://github.com/u2giants/theoracle/issues/2668) once PR [`#2637`](https://github.com/u2giants/theoracle/pull/2637) and `#2664` are `MERGED`.
   - Launch [`#2669`](https://github.com/u2giants/theoracle/issues/2669) once `#2665` is `MERGED` (check whether [`#2651`](https://github.com/u2giants/theoracle/issues/2651) already landed `db.get_pool()` locking; tell the `#2669` helper explicitly whether to implement or only test-verify `db.get_pool()`).
   - Launch [`#2666`](https://github.com/u2giants/theoracle/issues/2666) once `#2663` and `#2665` are `MERGED` (assign its unique SQL number after `#2665`'s number).
   *You'll know it worked when* all three Wave 2 PRs merge green with zero merge conflicts or duplicate SQL numbers.

5. **Dispatch Wave 3 helper ([`#2672`](https://github.com/u2giants/theoracle/issues/2672)).**
   Launch `#2672` once `#2666` and PR [`#2604`](https://github.com/u2giants/theoracle/pull/2604) are `MERGED`, and after checking [`#2658`](https://github.com/u2giants/theoracle/issues/2658) so `brain-request.ts`/`brain.ts`/`entity-admin.tsx` share one clean `AbortSignal` signature.
   *You'll know it worked when* `#2672`'s PR merges green and passes both web build/typecheck and Brain CI.

6. **Coordinate Brain releases and live proof before closing any issue.**
   - Web-only fix (`#2667` and the web half of `#2672`): verify auto-deployed Vercel live SHA on `https://oracle.designflow.app` and visual/DevTools proof.
   - Brain fixes (`#2663`–`#2666`, `#2668`–`#2672`): follow [`docs/agents/13-deployment.md`](https://github.com/u2giants/theoracle/blob/main/docs/agents/13-deployment.md) and coordinate the single Coolify release slot via [`#768`](https://github.com/u2giants/theoracle/issues/768) (batch multiple merged Brain PRs into one ordinary release when practical; run `#2665`/`#2666` concurrent index migrations cleanly via `migrate.py` on release).
   - Post signed live-proof evidence on each issue, check off `- [x] live proof`, and close the issue ONLY after live proof passes.
   *You'll know it worked when* `https://oracle-brain.designflow.app/health` and `https://oracle.designflow.app` report the released SHA, every issue's live check passes, and all ten issues `#2663`–`#2672` are `CLOSED`.

7. **Retire this handoff file.**
   Once all ten issues `#2663`–`#2672` are `CLOSED` with verified live proof and no follow-up remains, open a small PR deleting `HANDOFF.d/2026-12-25T2118Z-edge-dev-antigravity-perf-review-2026-12-25-coordinator.md` and merge it.
   *You'll know it worked when* this file is absent from `main` and `gh issue list --repo u2giants/theoracle --state open` shows zero open issues in `#2663`–`#2672`.

### Copy-paste Helper Brief (customize `<ISSUE>` and `<FILES>` per helper)

> You own GitHub issue `https://github.com/u2giants/theoracle/issues/<ISSUE>` in `u2giants/theoracle`. Read the full issue body, its `STATUS` table, and `https://github.com/u2giants/theoracle/blob/main/AGENTS.md` + `docs/agents/11-intentional-quirks.md` + `docs/agents/13-deployment.md` before editing. Work in your own worktree branched from fresh `origin/main`. Declare your task class first with `ai-task-gates start --class <code|shared-db>` (use `shared-db` whenever touching `.sql`). Touch ONLY `<FILES>` plus tests explicitly named in the issue. Run all `lead-only` steps yourself; delegate `helper-ok` steps to your tool's smaller model per `https://github.com/popcre/ai-devops/blob/main/templates/system/model-tier-delegation.md` (never a full-strength model). Never edit `apps/brain/brain/prompts/`. Never put secrets, employee names, real filenames, or company data in this public repo. Open a PR, sign every GitHub post with `ai-gh-signature`, wait for CI green, and do NOT release Coolify yourself — report back to the coordinator only when finished (with PR URL, test/CI proof, and any live-proof steps needed after release), blocked, or needing a shared resource/decision.

## 7. Constraints and gotchas in force

- **Coordinator discipline:** Coordinator does no implementation edits itself, keeps active helpers strictly file-disjoint, never lets any helper sit silent/stuck past 30 minutes (30-minute rule), and verifies every merged diff + live proof independently.
- **Branch & PR policy:** Never push directly to `main`. Plain `gh pr merge` once all checks are green (never `--admin` or `--squash`). `brain tests` is the only required check in branch protection — inspect all advisory checks before merging.
- **Task gates:** `code` for ordinary edits; `shared-db` for `.sql` files (`cmap` is Oracle's own schema, so no `popcre/shared-db` object claim is needed unless editing a shared-db table; `#2665`'s optional `packages/db/migrations/sql/15_employee_identities.sql` note should be verified against `packages/db` rules before touching).
- **SQL & retention:** Next free `cmap` SQL number is `160` (re-check `main` + open PRs). `#2665` MUST update `db.py` `_CONCURRENT_INDEX` before adding `DROP INDEX CONCURRENTLY`. Any new `cmap` table (none expected here) would register in [`apps/brain/brain/source_text.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/source_text.py).
- **Database safety:** Production scripts never use port 5432 session pooler; use transaction pooler port 6543 with `conn.read_only = True` for reads, and `migrate.py` on release for schema/index changes.
- **One Brain release at a time:** Coordinate through [`#768`](https://github.com/u2giants/theoracle/issues/768) so only one Coolify deployment runs at once.
- **No prompt edits:** Never modify `apps/brain/brain/prompts/`.
- **Public repo hygiene:** Zero secrets, employee names, emails, or real company filenames in issues, PRs, code, comments, or tests.

## 8. Access and environment

- **GitHub:** `gh` CLI authenticated as `u2giants`; sign every GitHub issue/PR comment with `ai-gh-signature`.
- **Secrets:** Stored in 1Password vault `vibe_coding` (referenced by vault/location only — never print or commit values). None of `#2663`–`#2672` require new secrets.
- **Web runtime:** Vercel (`prj_rP6Jlima7iK1paffEPhLqxlswGsC`, `https://oracle.designflow.app`), auto-deploys from `main`.
- **Brain runtime:** Coolify (`oracle-brain`, `https://oracle-brain.designflow.app/health`).
- **Tests:** Brain pytest requires Postgres + FalkorDB — use PR CI ([`brain-ci.yml`](https://github.com/u2giants/theoracle/blob/main/.github/workflows/brain-ci.yml)) when local Docker is unavailable; Web checks run `pnpm --filter @theoracle/web typecheck` / `build` / `test`.

## 9. Open questions and risks

- **Sibling issue overlap (highest coordination risk, logged 2026-12-25):**
  - [`#2654`](https://github.com/u2giants/theoracle/issues/2654) vs `#2663` (`mail_privacy.py`): serialize; whichever lands second rebases cleanly.
  - [`#2651`](https://github.com/u2giants/theoracle/issues/2651) vs `#2669` (`db.py:get_pool()`): verify `#2651` before launching `#2669` so the lock isn't implemented twice.
  - [`#2658`](https://github.com/u2giants/theoracle/issues/2658) vs `#2672` (`brain-request.ts`/`brain.ts`/`entity-admin.tsx` `AbortSignal`): align signature before launching `#2672`.
  - [`#2649`](https://github.com/u2giants/theoracle/issues/2649) Phase B (flat Brain root reorg): strictly scheduled after `#2267` closes; check before dispatching Wave 2/3 Brain helpers.
- **Pre-drop live verification in `#2665` (logged 2026-12-25):** The `#2665` plan requires a read-only `pg_stat_user_indexes` check on port 6543 confirming zero scans on the 4 GB entity HNSW index and redundant indexes before dropping them.
- **Live title-length check in `#2666` (logged 2026-12-25):** The `#2666` plan requires checking max `octet_length(title)` on `cmap.source` before creating the B-tree index so no oversized title fails `CREATE INDEX CONCURRENTLY`.
- **Order decision (December 25, 2026):** Run all six zero-conflict Wave 1 lanes (`#2667`, `#2670`, `#2671`, `#2664`, `#2665`, plus `#2663` once `#2654` is checked) in parallel first, then Wave 2 (`#2668` after PR `#2637` + `#2664`, `#2669` after `#2665` + `#2651` check, `#2666` after `#2663` + `#2665`), then Wave 3 (`#2672` after `#2666` + PR `#2604` + `#2658` check), and batch Brain Coolify releases through `#768`.

## Mandatory Handoff Completeness Gate (verified 2026-12-25)

1. **Could a brand-new developer with zero project or session context continue without asking a single question?**
   **Yes** — §1 defines the app, stack, and runtimes; §3 gives the Wave/Lane table with exact file scopes, overlaps, and GitHub URLs; §5 documents every root cause, live Brain commit `bb59072f`, next SQL number `160`, and overlapping PRs/coordinators; §6 provides numbered steps with verification gates and a copy-paste Helper Brief.
2. **Could they continue as effectively as this session right now?**
   **Yes** — §0 records every settled owner ruling; §4 records every non-bug/intentional quirk verified and every trap avoided (stale worktree, `DROP INDEX CONCURRENTLY` transaction rule, duplicate prevention across `#2278`–`#2307`); §7 and §9 preserve every standing constraint and overlap risk.
3. **Does it pass every item of the `handoff-writer` checklist?**
   **Yes** — contract block + all 10 sections (`§0`–`§9`) present, §0 sweep completed, GitHub URLs only (zero machine-local paths), secrets referenced by vault only, commit/push/deploy status explicit, and every step in §6 has a concrete `"You'll know it worked when"` gate.
