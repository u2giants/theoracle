---
summary: "Seven new architecture fixes (#2643 to #2649) from the 2026-12-25 review (#2650) are planned and ready for a coordinator to run with individual helpers."
kind: handoff
status: OPEN
read-when: "Coordinating or implementing any of the 2026-12-25 architecture fixes in issues 2643 to 2649 (#2650)."
issue: 2650
owner: antigravity/architecture-2026-12-25-coordinator
---

# Architecture fixes (2026-12-25): coordinate one helper per issue (#2643 to #2649)

Written December 25, 2026, at 4:10 PM EST, on edge-dev. The `issue:` above is [#2650](https://github.com/u2giants/theoracle/issues/2650), which holds the 2026-12-25 review, growth delta since [#2270](https://github.com/u2giants/theoracle/issues/2270), and conflict-free order of work. This file is finished only when all seven fixes ([#2643](https://github.com/u2giants/theoracle/issues/2643)–[#2649](https://github.com/u2giants/theoracle/issues/2649)) are closed with live proof.

## 0. ⚠️ BUSINESS DECISIONS ONLY THE OWNER CAN MAKE

None — nothing in this workstream needs the owner before it starts.

**Already settled — do NOT re-ask:**
- Albert authorized starting a coordinator session and individual helpers on December 25, 2026, in these words: *"give me a prompt for a new session to act as coordinator and have individual helpers fix each"*.
- Oracle may be taken down for a release at any time without losing data or queued jobs (Albert, December 22, 2026: *"Oracle is not a production system. You can take it down whenever you want."*).
- Exhausted direct AI credit is normal, not a fault; never ask for a top-up (Albert, December 15, 2026).
- `POST /answer` is allowed while an administrator views Oracle as another employee, recording no conversation turn under that employee (Albert, December 14, 2026).
- Only checks that stop production-data damage, secret leaks, or privacy leaks may block merges; structure/lint checks stay advisory (owner ruling, October 30, 2026).
- Email sign-in ([#981](https://github.com/u2giants/theoracle/issues/981)) is parked last and is out of scope.

## 1. What this application is

The Oracle is POP Creations' internal Company Map: it reads company email, Teams chats, ClickUp tasks, meeting transcripts, and order records into a map of how the business works, and answers staff questions with quoted source evidence. Code: [u2giants/theoracle](https://github.com/u2giants/theoracle), a public repository (`main` branch).

- **Web app:** [apps/web](https://github.com/u2giants/theoracle/tree/main/apps/web) — Next.js 16 on Vercel (`https://oracle.designflow.app`). Vercel auto-deploys every merge to `main`.
- **Brain service:** [apps/brain](https://github.com/u2giants/theoracle/tree/main/apps/brain) — Python 3.12 FastAPI service and multi-lane background workers on Coolify (`oracle-brain`, `https://oracle-brain.designflow.app/health`). A merge builds an image; putting it live is a separate release following [docs/agents/13-deployment.md](https://github.com/u2giants/theoracle/blob/main/docs/agents/13-deployment.md).
- **Database:** Supabase Postgres. Schema `cmap` belongs to Oracle alone (`apps/brain/brain/sql/*.sql`); five live `public` identity tables belong to [packages/db](https://github.com/u2giants/theoracle/tree/main/packages/db).
- **Graph copy:** FalkorDB holds a rebuildable copy of the map (advisory only — never authoritative for durable state or spend caps).

## 2. What we set out to do this session, and why

Albert asked to pull the latest repo, perform a full architecture review across seven dimensions (overall structure and layering, separation of concerns, coupling and cohesion, dependency direction, scalability bottlenecks, missing abstractions or over-engineering, and domain alignment), and file a standalone `implementation-plan-writer` plan as a GitHub issue for each finding.

We synced to commit [`70906371`](https://github.com/u2giants/theoracle/commit/709063711ac52eb5bf75b01f3eff01c93b5381a4), cross-referenced the 2026-12-24 architecture review ([#2270](https://github.com/u2giants/theoracle/issues/2270), issues `#2263`–`#2269`), maintainability review (`#2101`–`#2110`), and performance review (`#2278`–`#2307`) so nothing was duplicated, and published master roadmap [#2650](https://github.com/u2giants/theoracle/issues/2650) plus seven new self-audited 13-section plan issues (`#2643`–`#2649`).

The next session acts strictly as **coordinator**: it checks active PRs and sibling coordinators, starts one helper per issue in wave order, prevents two helpers from touching the same file, coordinates Brain releases through `#768`, verifies every landed PR and live proof itself, and closes each issue. It performs no fixes itself.

## 3. Current state — what is true right now

All eight issues (`#2643`–`#2650`) are published, cross-linked, and verified `OPEN` on GitHub. **Zero fixes are started: no branch, PR, release, or DB claim exists for any of `#2643`–`#2649`.**

| Wave | Priority | Issue | What it fixes | Main files | Start when |
|---|---|---|---|---|---|
| 1 | P0 | [#2643](https://github.com/u2giants/theoracle/issues/2643) | Web proxy default-deny allowlist, Brain `x-viewing-as` read-only check, dedicated `ORACLE_IMPERSONATION_SECRET` | `apps/web/lib/brain-proxy-policy.ts`, `apps/web/app/api/brain/[...path]/route.ts`, `apps/web/lib/auth-guard.ts`, `apps/brain/brain/api/deps.py` | **Now, first** (zero open PR overlap) |
| 1 | P3 | [#2649](https://github.com/u2giants/theoracle/issues/2649) Phase A (Steps 1–3) | Delete 4,774 lines of orphaned Oracle 2 JSON fixtures + superseded SQL; prune 11 dead Graph exports; proxy tenant-user lookup via Brain | `apps/web/lib/replacement-contract-schema/`, `apps/web/lib/microsoft-graph.ts`, `apps/brain/brain/graph_ms.py`, new `api/directory.py` | **Now** (Steps 1–2 zero overlap; Step 3 coordinates with `#2643` allowlist so `directory/tenant-users` stays non-browser) |
| 1 | P2 | [#2647](https://github.com/u2giants/theoracle/issues/2647) Steps 1–3 | Add `external_readonly_connection()` & `cli_connection()` in `db.py`; migrate 15 direct `psycopg.connect` bypasses + advisory CI check | `apps/brain/brain/db.py`, 6 external readers, 8 CLI intake/extract files, `clickup_inventory.py` | Step 1 **now**; wait for PR [#2548](https://github.com/u2giants/theoracle/pull/2548) (`late_samples.py`) and PR [#2637](https://github.com/u2giants/theoracle/pull/2637) (`clickup.py`, `sizing.py`) before editing those files |
| 1 | P2 | [#2646](https://github.com/u2giants/theoracle/issues/2646) Steps 1–3 | Unified `intake/file_pipeline.py` (SSRF + ZIP bomb + PDF fallback + dedupe/upsert) across ClickUp & Teams/email files | new `intake/file_pipeline.py`, `intake/clickup_files.py`, `intake/message_files.py` | Steps 1–2 **now**; wait for PR [#2638](https://github.com/u2giants/theoracle/pull/2638) (`message_files.py`) before Step 3 |
| 2 | P1 | [#2644](https://github.com/u2giants/theoracle/issues/2644) | Postgres-backed AI breakers, role-safe concurrency caps, `ai_cost` flush guard, `urllib.request` → `httpx` | `llm.py`, `llm_batch.py`, `ai_cost.py`, `seats.py`, `provider_registry.py`, `config.py`, new `brain/ai/` | Before [#2264](https://github.com/u2giants/theoracle/issues/2264) Step 5 container split goes live; wait for PR [#2635](https://github.com/u2giants/theoracle/pull/2635) & PR [#2636](https://github.com/u2giants/theoracle/pull/2636) (`llm.py`, `config.py`) and check `#2101` |
| 2 | P2 | [#2648](https://github.com/u2giants/theoracle/issues/2648) | Unified human feedback/correction loop (`feedback_loop.py` + `applied_effect_refs` + `#2603` helper + resolve `reassign`) | new `feedback_loop.py`, `api/correction_notes.py`, `api/flags.py`, `corrections.py`, `corrections-client.tsx` | Step 1 audit **now**; wait for PR [#2604](https://github.com/u2giants/theoracle/pull/2604) & PR [#2610](https://github.com/u2giants/theoracle/pull/2610) (`corrections.py`) before editing `corrections.py` |
| 3 | P1 | [#2645](https://github.com/u2giants/theoracle/issues/2645) | FastAPI-free `brain/services/` domain layer, unified `source_visible_sql` / `LIVE_SOURCE_SQL`, shared Web+MCP reads, advisory API-SQL ratchet | `brain/services/`, `visibility.py`, `api/map.py`, `api/decisions.py`, `api/mcp_capabilities.py`, `api/sources.py`, `api/entities.py`, `api/eval.py`, `api/colab.py` | After `#2267` Step 2 & `#2268` Step 2 (and `#2102`/`#2103` where overlapping) |
| 3 | P2 | [#2647](https://github.com/u2giants/theoracle/issues/2647) Step 4 | Bounded shared `executors.py` with FastAPI `_lifespan` shutdown | new `brain/executors.py`, `main.py`, `__main__.py`, `answer/answer.py`, `graph/communities.py` | After `#2102`/`#2103` (and PR [#2604](https://github.com/u2giants/theoracle/pull/2604)) merge |
| 3 | P2 | [#2646](https://github.com/u2giants/theoracle/issues/2646) Step 4 | Extract `Connector` protocol out of 2,278-line `intake/collect.py` | new `intake/connector.py`, `intake/collect.py` | After `#2646` Steps 1–3 and coordinated with `#2281`/`#2286`/`#2287`/`#2288` |
| 4 | P3 | [#2649](https://github.com/u2giants/theoracle/issues/2649) Phase B (Step 4) | Organize 69 flat `apps/brain/brain/*.py` modules into `brain/infra/`, `brain/domain/`, `brain/operations/` | `apps/brain/brain/*.py`, `docs/agents/04-repository-structure.md`, `07-task-to-file-navigation.md` | Strictly after [#2267](https://github.com/u2giants/theoracle/issues/2267) is **CLOSED** |

**Commit / push / deploy status of this session:**
- Code changed: **none** (read-only architecture review + GitHub issues + this handoff PR).
- Baseline commit reviewed: [`70906371`](https://github.com/u2giants/theoracle/commit/709063711ac52eb5bf75b01f3eff01c93b5381a4). `origin/main` advanced to [`e5e565f1`](https://github.com/u2giants/theoracle/commit/e5e565f1d2294fbc6f6b0f253d6ad72051b3f1ec) during wrap-up.
- Handoff branch: `docs/2650-architecture-coordinator-handoff` (PR opened and merged during this wrap-up; this file lives at `https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-25T2110Z-edge-dev-antigravity-architecture-2026-12-25-coordinator.md` once merged).

## 4. Everything we tried that did NOT work

- **Reading the initial worktree before syncing:** The worktree started at `793d2a74` (#1582), over 1,000 PRs behind `origin/main` (`70906371`). Fixed immediately by fast-forwarding before doing any analysis.
- **Line counting with PowerShell `Get-Content -ReadCount 0 | Measure-Object -Line`:** Returned `1` line per file because `-ReadCount 0` wraps the whole file into a single array object. Switched to `System.IO.StreamReader.ReadLine()` and Python line counting to get verified figures.
- **Inline multi-KB bodies in Windows shell commands:** Avoided by writing every issue body to a file and passing `--body-file` to `gh issue create` / `gh issue edit`.
- **Avoiding false findings from intentional quirks:** Verified and intentionally did NOT file issues for `TRACKED_SOURCE_SQL` omitting `checked_file_sql` (deliberate so the switch hides files without wiping stored reports), `api/entities.py` auth (all 6 routes already use `require_admin`), `api/eval.py` approver checks (department-scoped by design), or ClickUp `private_papers` (checked in `read/pipeline.py`).
- **Avoiding duplicate issues:** Cross-referenced `#2263`–`#2269`, `#2101`–`#2110`, and `#2278`–`#2307` instead of re-filing import cycles, process split, FalkorDB swap, job registry, Web↔Brain schema check, Drizzle snapshot, or long-function splits.
- **Putting structure checks in required `brain tests`:** Ruled out per owner ruling 2026-10-30. Both `#2645` (`check_api_sql_ratchet.py`) and `#2647` (`check_db_connect.py`) put their AST checks in advisory jobs.
- **Running Brain pytest locally on Windows without Postgres:** Use PR CI (`brain-ci.yml`), which provisions real Postgres and FalkorDB.

## 5. Root causes and key findings

All measurements were taken at [`70906371`](https://github.com/u2giants/theoracle/commit/709063711ac52eb5bf75b01f3eff01c93b5381a4). Always find code by **symbol name**, not line number, because `main` moves rapidly.

- **Growth delta since `#2270` (`a7765d90`):** Brain grew from 194 → **222 `.py` modules** (~90.7k → **101,688 source lines**); main hidden import cycle grew from 54 → **66 modules**; core cycle grew from 7 → **9 modules**; `answer/answer.py` grew from 5,089 → **5,868 lines**; `run_communities()` grew from 941 → **1,108 lines**. Positive progress: `#2263` Steps 1–4 landed with [`apps/brain/brain/source_text.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/source_text.py) guarding every `cmap` table.
- **Live Brain release & SQL counter (from [#768](https://github.com/u2giants/theoracle/issues/768) comments on Dec 25):** Live commit `bb59072f9a9465956f77e59048ceec1508488124` (2:19 PM EST Dec 25). **Next free `cmap` SQL number: `160`** (check open PRs too). `#2608` (`1b14c6c0`) queued a Coolify compose update (`oracle-brain-logs` volume + fixed log dir) for the next ordinary Brain release.
- **Active open PRs that overlap our files (checked 4:08 PM EST, Dec 25):**

| PR | Touches | Affects |
|---|---|---|
| [#2639](https://github.com/u2giants/theoracle/pull/2639) | `intake/held_copies.py` | none directly |
| [#2638](https://github.com/u2giants/theoracle/pull/2638) | `intake/message_files.py`, `email_files.py`, `private_papers.py` | `#2646` Step 3 |
| [#2637](https://github.com/u2giants/theoracle/pull/2637) | `intake/clickup.py`, `clickup_replies.py`, `sizing.py` | `#2647` Step 3 |
| [#2636](https://github.com/u2giants/theoracle/pull/2636) | `api/sources.py`, `config.py`, `decisions.py`, `embed.py`, `relations.py`, `llm.py` | `#2644`, `#2645` |
| [#2635](https://github.com/u2giants/theoracle/pull/2635) | `decisions.py`, `embed.py`, `relations.py`, `llm.py` | `#2644` |
| [#2610](https://github.com/u2giants/theoracle/pull/2610) | `answer/calc.py`, `colab_bakeoff.py`, `config.py`, `corrections.py`, `eval/` | `#2644`, `#2648`, `#2645` |
| [#2604](https://github.com/u2giants/theoracle/pull/2604) | `answer/answer.py`, `tests/test_corrections.py`, `test_intake_collect.py` | `#2647` Step 4, `#2648`, `#2646` |
| [#2548](https://github.com/u2giants/theoracle/pull/2548) | `late_samples.py` | `#2647` Step 2 |
| [#2042](https://github.com/u2giants/theoracle/pull/2042) (draft) | `__main__.py`, `passage_index.py`, `sql/095`, `worker.py` | `#2647` Step 4 |

- **Sibling coordinators & issue states (checked 4:08 PM EST, Dec 25):**
  - 2026-12-24 Architecture coordinator ([#2270](https://github.com/u2giants/theoracle/issues/2270), [its handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-25T0305Z-916-alien-claude-architecture-coordinator.md)): `#2263`–`#2269` all `OPEN`.
  - Maintainability coordinator ([#2107](https://github.com/u2giants/theoracle/issues/2107), [its handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-24T2106Z-916-alien-claude-maintainability-coordinator.md)): `#2104`, `#2105`, `#2106`, `#2109` are **CLOSED**; `#2101`, `#2102`, `#2103`, `#2107`, `#2108`, `#2110` are **OPEN**.
  - Performance issues `#2278`–`#2307` are `OPEN`.

- **Pre-existing unrelated `ai-doc-health` faults (observed during wrap-up, NOT introduced by us and NOT fixed under scope freeze):** 5 faults in `docs/verification/meetings/live-proof.md` (`status 'active'`), 3 `evals/bakeoffs/` summaries over 160 chars (`2026-12-24-meeting-fluff.md`, `2026-12-25-blank-table-rows.md`, `2026-12-25-rule-against-practice.md`), and stale `docs/INDEX.md`.

## 6. Exact next steps

1. **Refresh the live ground.** Read [AGENTS.md](https://github.com/u2giants/theoracle/blob/main/AGENTS.md), this file, [#2650](https://github.com/u2giants/theoracle/issues/2650), issues `#2643`–`#2649`, current `gh pr list --state open`, and the latest comments on [#768](https://github.com/u2giants/theoracle/issues/768). *You'll know it worked when* you can state who holds the Brain release slot, the next free SQL number, and which open PRs overlap Wave 1 files.
2. **Coordinate with sibling coordinators.** Check the active `#2270` and `#2107` handoffs/issues so no two active helpers edit the same file (especially `llm.py`, `config.py`, `message_files.py`, `corrections.py`, `api/map.py`, `api/decisions.py`, `api/sources.py`, `answer/answer.py`, `graph/communities.py`). *You'll know it worked when* your active file-ownership table has zero collisions.
3. **Dispatch Wave 1 helpers in parallel (one helper per issue, separate git worktrees off current `main`):** start `#2643` (P0 first), `#2649` Phase A (Steps 1–2 immediately; Step 3 coordinated with `#2643`'s allowlist), `#2647` Step 1 (and Steps 2–3 excluding files held by open PRs `#2548`/`#2637`), and `#2646` Steps 1–2 (hold Step 3 until `#2638` clears `message_files.py`). You may also dispatch read-only `#2648` Step 1 audit. *You'll know it worked when* each started helper returned its id/handle and every active file is owned by exactly one helper.
4. **Advance to Wave 2, Wave 3, and Wave 4 as each prerequisite merges.** Verify every prerequisite PR is `MERGED` on GitHub before dispatching downstream steps (`#2644` before `#2264` Step 5; `#2645` after `#2267` Step 2 & `#2268` Step 2; `#2649` Phase B strictly after `#2267` closes). *You'll know it worked when* no blocked step starts early and no two active helpers touch the same file.
5. **Coordinate Brain releases.** One Brain release at a time via [#768](https://github.com/u2giants/theoracle/issues/768), following [docs/agents/13-deployment.md](https://github.com/u2giants/theoracle/blob/main/docs/agents/13-deployment.md). Note `#2608`'s pending Coolify compose change on the next ordinary release. Release `#2643` first so the trust-boundary hardening lands live promptly. *You'll know it worked when* `/health` is green, live SHA matches `main`, and `GET /worker/drain` reports `"draining": false`.
6. **Verify every deliverable independently before closing.** Read the merged diff, confirm CI `brain tests` + web checks passed, and check live proof on the issue itself. Only then close the issue and tick its checkbox on [#2650](https://github.com/u2giants/theoracle/issues/2650). *You'll know it worked when* each closed issue links to concrete artifact/live proof.
7. **Close out.** Once all seven issues (`#2643`–`#2649`) are closed with live proof, close [#2650](https://github.com/u2giants/theoracle/issues/2650), delete this `HANDOFF.d/` file in the final PR, and send Albert a short plain-English summary. *You'll know it worked when* all eight issues show `CLOSED` and this file is removed from `main`.

### Helper brief (give one per issue, substituting `#N` and its wave/overlap note)

> You own GitHub issue `#N` in `u2giants/theoracle`, and only that issue. Read `AGENTS.md`, then the whole issue — it is your standalone 13-section plan. Check open PRs and find code by symbol name (baseline `70906371`). Work in your own git worktree off current `main`, run `ai-task-gates start --class <class>` (`shared-db` for `.sql` files, `deployment` for `.github/workflows/`, `code` otherwise), and follow each step's `lead-only` / `helper-ok` marks per `https://github.com/popcre/ai-devops/blob/main/templates/system/model-tier-delegation.md`. Open small PRs; merge only once all checks finish green (never `--admin` or `--squash`, never push to `main`). Touch only files your plan names; ask the coordinator before touching any extra file or taking the Brain release slot. Never put secrets, employee names, real filenames, or company data in the public repo. Sign every GitHub post with `ai-gh-signature`. Report back only when finished, blocked, or needing a decision or the release slot.

## 7. Constraints and gotchas in force

- **Coordinator role:** Does no fix work itself, keeps active helpers strictly file-disjoint, and verifies merged diffs + live proof rather than trusting helper summaries alone.
- **Branch/PR policy:** Never push directly to `main`. Small PRs; AI merges on green (no `--admin` or `--squash`). `brain tests` is the only required blocking check — read all advisory checks before merging.
- **Task gates:** `code` for ordinary edits; `shared-db` for `.sql` files (`cmap` is Oracle's own, so no shared-db claim process needed); `deployment` for `.github/workflows/`.
- **SQL & retention:** Next free `cmap` SQL number is **160** (check open PRs too). Every new `cmap` table must register in `apps/brain/brain/source_text.py` (`tests/test_source_text_register.py`).
- **Database safety:** Production scripts never use port 5432 session pooler; read via Supabase MCP, write via `migrate.py` on release or port 6543 transaction mode.
- **30-minute rule:** No hold, wait, retry, or timeout > 30 minutes. Retake any helper stuck or silent for 30 minutes.
- **Quirks check:** Moving Brain modules in `#2649` Phase B requires running `scripts/check-quirks-code-refs.py` and checking `source_text.py` dotted `enforced_by` paths.
- **Public repo privacy:** Zero secrets, employee names, emails, or real company files in issues, PRs, code, or tests.

## 8. Access and environment

- GitHub CLI: `gh` authenticated as `u2giants`. Sign all GitHub posts using `ai-gh-signature`.
- Secrets live in 1Password vault `vibe_coding` (titles only — never print values). `#2643` Step 4 creates a new credential item `Oracle Impersonation Secret - The Oracle` and sets `ORACLE_IMPERSONATION_SECRET` in Vercel Production/Preview.
- Web runtime: Vercel (`prj_rP6Jlima7iK1paffEPhLqxlswGsC`, `https://oracle.designflow.app`).
- Brain runtime: Coolify (`oracle-brain`, `https://oracle-brain.designflow.app/health`).
- Brain tests require Postgres + FalkorDB — rely on PR CI `brain-ci.yml` when local Docker is unavailable.

## 9. Open questions and risks

- **Multi-coordinator file collisions (highest risk):** Three coordinators (`#2650`, `#2270`, `#2107`) plus `#2278`–`#2307` and 9 open PRs share this repo. Mitigated by the Wave 1–4 table and checking live open PRs before dispatching every helper.
- **`#2643` secret cutover:** Hard cutover vs 1-hour dual-verify for `ORACLE_IMPERSONATION_SECRET` (recommended: hard cutover since cookie TTL is 1h and Oracle is non-critical per Dec 22 ruling).
- **`#2644` sequencing:** Must land before or with `#2264` Step 5 container split so rate limits, breakers, and spend caps hold across both processes.
- **`#2648` Step 1:** Live count check determines whether any `cmap.correction` row uses `action = 'reassign'`.
- **`#2649` Phase B:** Strictly wait until `#2267` closes to avoid large merge conflicts.
- **Order decision (December 25, 2026):** Trust-boundary security (`#2643`) first, dead-code/Graph cleanup (`#2649` Phase A) and zero-conflict DB/file hardening next, shared multi-process AI runtime (`#2644`) before `#2264` splits containers, and service-layer/executor/root-folder reorganizations last after overlapping PRs settle.

## Mandatory Handoff Completeness Gate (preserved audit)

1. **Is it comprehensive enough that a brand-new developer with no project knowledge and no session context could pick up where I left off and not skip a beat?**
   **Yes** — §1 explains the app, stack, and URLs; §3 gives the exact Wave 1–4 state table with GitHub URLs for every issue; §5 lists all 9 open PRs, live Brain release `bb59072f`, next SQL number `160`, and sibling coordinators; §6 gives numbered executable steps plus the copy-paste Helper Brief.
2. **Is it detailed enough that they could continue as well as I could right now, with all my session knowledge and the relevant background and purpose?**
   **Yes** — §0 captures every settled owner ruling and authorization; §4 documents every dead end, intentional quirk verified as non-bug, and duplicate avoided; §5 records the exact growth delta since `#2270` (`a7765d90`) and the pending `#2608` Coolify compose update; §7 preserves every standing rule and trap.
3. **Is every single relevant detail needed for flawless execution included: background, goals, intended outcome, current state, failures, decisions, constraints, risks, exact next actions, and verification evidence?**
   **Yes** — all 10 sections (`§0`–`§9`) are present, every reference uses GitHub URLs (zero machine-local paths), secrets are referenced by vault/item title only, and every step in §6 has a concrete `"You'll know it worked when"` verification gate.
