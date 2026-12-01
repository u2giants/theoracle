---
issue: 768
status: OPEN
owner: docs/plan-context-layer-messy-stream-brain
---

# Handoff — Context Layer & Messy-Stream Company Brain Implementation Plan

Written `2026-12-01 4:10 PM EST` (`2026-12-01T2109Z`) on `edge-dev` by Antigravity session `aabdbba6` for Albert Hazan.
Tracking issue: [u2giants/theoracle#768](https://github.com/u2giants/theoracle/issues/768).
Implementation plan (authoritative build spec — read its `STATUS` table first): [plan_context_layer_and_messy_stream_brain.md](../plan_context_layer_and_messy_stream_brain.md) (on `main` once merged: [`plan_context_layer_and_messy_stream_brain.md`](https://github.com/u2giants/theoracle/blob/main/plan_context_layer_and_messy_stream_brain.md)).
Successor rule: delete this handoff file in the closing PR/commit only after every phase in `plan_context_layer_and_messy_stream_brain.md` is committed, pushed, live-verified on `main`, and issue `#768` is closed.

---

## 0. ⚠️ BUSINESS DECISIONS ONLY THE OWNER CAN MAKE

**Nothing blocks Step 1.1.** Every item below has a safe default so the next session should start executing Phase 1 immediately without waiting on Albert.

### Recoverable defaults (only surface if Albert wants to adjust)

1. **Initial continuous-intake staff roster (Step 1.1):** Currently seeded with the 4 employees already authorized under `#607` (Jessica Cortazar, Carlos Corral, Ilona Kereki, Laura Arevalo).
   - *Recommendation:* Keep those 4 as the starter roster; Albert or an admin can toggle additional staff anytime on `/map/sources` once Phase 1 ships.
2. **Starter wording of the 1-page Company Constitution (Step 6.1):** Seeded from POP Creations' existing authoritative executive walkthroughs (`<= 1,000` tokens).
   - *Recommendation:* Ship v1 drafted from existing authoritative sources and let Albert edit it directly on `/map/constitution`.
3. **Which external AI clients receive the read-only MCP bearer token first (Step 7.1):**
   - *Recommendation:* Provision `ORACLE_MCP_TOKEN` in 1Password `vibe_coding` for Claude / ChatGPT / Copilot / Antigravity once Phase 7 is live.

### Already settled — do NOT re-ask

- **2026-12-01 (Albert, verbatim):** *"We don't have, nor can we build a hand kept wiki. We will have to continue building out the system's knowledge from messy emails, Microsoft teams chats, clickup activity, and chats directly with employees."* — Never require manual SOP authoring or a Notion hub.
- **2026-10-27 (Albert):** No per-fact approval queue; no permissions beyond login + `is_admin` (+ existing `can_correct` and read-only `ORACLE_MCP_TOKEN`); FalkorDB stays rebuildable from Postgres `cmap`.
- **2026-11-16 (Albert):** Weekly Monday briefings (`#520` I4) stay deferred; prioritize collection and knowledge quality first. Order-to-ship lead times and late shipments are `#520` J1's first metric feed.
- **2026-11-18 (Albert, `#607` L9):** No frontier models in bulk message-stream processing.
- **2026-11-19 & 2026-11-23 (Albert, `#607` L1):** Exact verbatim quotes are permanently locked for message-derived facts.
- **2026-11-20 (Owner rule):** No automated wait, retry backoff, lease, or hold may exceed 30 minutes (`<= 1800`s).

---

## 1. What this application is

The Oracle ([`u2giants/theoracle`](https://github.com/u2giants/theoracle)) is the Company Map for POP Creations / Spruce Line. It ingests company documents, flowcharts, meeting transcripts, ClickUp tasks, Microsoft Teams chats, emails, and direct employee interviews into a structured knowledge map, answers employee questions with verbatim source citations, and interviews staff over Teams to fill gaps.

- **Web (`apps/web`):** Next.js 16 on Vercel ([`https://oracle.designflow.app`](https://oracle.designflow.app)), proxying `/api/brain/*` to `apps/brain` and hosting Teams/Recall routes.
- **Brain (`apps/brain`):** Python 3.12 FastAPI + single-process worker loop ([`worker.py`](https://github.com/u2giants/theoracle/blob/bc28d429817a1e1828e6022f3c4e577e2040446a/apps/brain/brain/worker.py)) on Coolify service `oracle-brain` ([`https://oracle-brain.designflow.app`](https://oracle-brain.designflow.app)).
- **Database:** Oracle's own Supabase Postgres project (1Password item `qcuyabwseaptvuzvtjejffi2ou`, schema `cmap` — **not** `popcre/shared-db`), migrated at brain startup from [`apps/brain/brain/sql/`](https://github.com/u2giants/theoracle/tree/bc28d429817a1e1828e6022f3c4e577e2040446a/apps/brain/brain/sql), plus rebuildable FalkorDB `company` graph ([`project.py`](https://github.com/u2giants/theoracle/blob/bc28d429817a1e1828e6022f3c4e577e2040446a/apps/brain/brain/graph/project.py)).

---

## 2. What we set out to do this session, and why

Albert shared 25 external references across two rounds (5 engineering articles/repos + 2 Reddit discussions on why company brains fail to see the big picture, followed by 17 additional context-graph, process-mining/OCEL 2.0, GraphRAG, digital-brain whitepapers, and an attached scientific workflow PDF) and asked for a concrete implementation plan integrating their strong ideas specifically for POP Creations' **no-wiki, messy-stream** environment, followed by 2-round adversarial codebase debates with both Codex (`gpt-6.2-astra`, `medium`, `APPROVE_WITH_REVISIONS`) and Muse Spark (`muse-spark-1.3-contributor`, `VERDICT: APPROVE`).

This planning session created, debated, and registered [`plan_context_layer_and_messy_stream_brain.md`](https://github.com/u2giants/theoracle/blob/main/plan_context_layer_and_messy_stream_brain.md) (Phases 1–9, 24 Steps `1.1`–`9.2`) and opened [u2giants/theoracle#768](https://github.com/u2giants/theoracle/issues/768). No application code in `apps/brain` or `apps/web` was modified yet.

---

## 3. Current state — what is true right now

Verified against `main` commit [`cbadcb51`](https://github.com/u2giants/theoracle/commit/cbadcb5157da3da592f6d66aca00ec62aaf4c8ad) (2026-12-01, PR `#770`):

- **Implemented and live (do not rebuild):**
  - Source authority (`authoritative|standard`, `8.0×`) and role (`ideal_policy|observed_practice|reference`) + 180-day recency decay in [`043_source_authority_and_scoring.sql`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/brain/sql/043_source_authority_and_scoring.sql) and [`scoring.py`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/brain/scoring.py).
  - 4-way `#607` intake gate (`knowledge` → `full` vs `transactional_routine` → `rag_only`) in [`gate.py`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/brain/intake/gate.py), [`intake_gate.md`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/brain/prompts/intake_gate.md), and [`ingest.py`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/brain/intake/ingest.py).
  - Employee text corrections + AI triage in [`correction_notes.py`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/brain/api/correction_notes.py), [`042_employee_corrections.sql`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/brain/sql/042_employee_corrections.sql), and [`044_correction_note_ai_triage.sql`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/brain/sql/044_correction_note_ai_triage.sql).
  - Worker drain switch in [`045_worker_drain.sql`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/brain/sql/045_worker_drain.sql) and [`worker.py#L69-L138`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/brain/worker.py#L69-L138).
- **Not started (`⬜ open`, ready at Step 1.1):**
  - All 24 rows (`1.1`–`9.2`) in `plan_context_layer_and_messy_stream_brain.md`. Latest SQL migration on `main` is `045_worker_drain.sql`; next free SQL number is **`046`** (plan allocates `046`–`053`).
- **Commit / push / deploy status of THIS planning work:** Updated and ready to merge onto `main` under PR #2 for `plan_context_layer_and_messy_stream_brain.md` (docs/plan only — no production deploy triggered).

---

## 4. Everything we tried that did NOT work

1. **Direct HTTP / Chrome DevTools read of the two Reddit URLs (`r/ModernOperators`, `r/AI_Agents`):**
   - *What happened:* Both `urllib` `.json` requests returned `HTTP 403: Blocked`, and the browser subagent hit `Could not find DevToolsActivePort` (Chrome remote debugging disabled on `edge-dev`).
   - *Resolution:* Resolved both share links via HTTP 301 `Location` (`1umq3wp` and `1s38cwn`) and retrieved their architecture summaries via `search_web` against `reddit.com`. Some paywalled/JS links (`youtu.be`, `journals.sagepub.com`) similarly yielded partial/abstract metadata; recorded honestly in `plan_context_layer_and_messy_stream_brain.md` §3.
2. **Initial `ai-task-gates` class consideration (`prose` vs `code`):**
   - *What happened:* Checked [`.ai-devops/task-gates.json`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/.ai-devops/task-gates.json#L4-L25) before editing and saw `plan_*.md`, `AGENTS.md`, and `HANDOFF.d/**` are classified as `code`, not `prose`. Declared `code` cleanly up front.
3. **Approaches rejected/deferred via internal audit & 2-round Codex (`gpt-6.2-astra`, `medium`) + Muse Spark (`muse-spark-1.3-contributor`) debates (do not re-introduce):**
   - Notion/GBrain wiki-first manual SOP authoring; replacing `apps/brain` with FalkorDB `GraphRAG-SDK`; nightly Dream playbook synthesis (`playbook_candidate`/`dream_run`/`dream.py` — deferred in favor of `#520` `I6` + Step `8.2`); runtime `decompose.py` multi-hop splitter (keep multi-hop eval fixtures in `5.3` only); default-on `relations.py` prior context before offline precision audit; hardcoding staff emails in `046` public SQL; unconditional `process_mining` or authoring `053` before `047` proves `>= 30` qualifying cases (`BRAIN_PROCESS_MINING_ENABLED=false` default); `flat` seat fallback on `glossary_drift`; mutating `028`-owned `relation.status` during `resolve.py` expiration; `pm4py`/XES/LTL bloat; van der Aalst passages/PPR/label-propagation/`level 0` until evals justify; per-document RBAC/ACLs; making FalkorDB non-rebuildable; frontier models on bulk messages; default-on proactive Teams digests; flat non-lazy MCP `tools/list`; usage learnings overriding quotes/authority; duplicating `#520` `J1` scalar KPIs or hard-depending on open `#520` tables. Full table in `plan_context_layer_and_messy_stream_brain.md` §7.

---

## 5. Root causes and key findings

Auditing the live codebase and debating with Codex (`gpt-6.2-astra`) and Muse Spark (`muse-spark-1.3-contributor`) against the 25 external references revealed:
- [`worker.py#L348-L351`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/brain/worker.py#L348-L351) only queues `intake_ingest` (staging → `cmap.source`); [`clickup.py`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/brain/intake/clickup.py), [`graph_chats.py`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/brain/intake/graph_chats.py), and [`graph_mail.py`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/brain/intake/graph_mail.py) are still manual CLI scripts. Commit-time invalidation on source deletion/retraction (`046`) is needed before incremental re-ingestion runs continuously.
- [`clickup.py#L62-L82`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/brain/intake/clickup.py#L62-L82) formats structured task headers into prose instead of projecting deterministic mentions/relations and OCEL 2.0 operational events (`047`) with composite `(chunk_id, source_id)` provenance and slice coverage (`cmap.process_coverage`).
- [`process_pass.py#L60`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/brain/process_pass.py#L60) omits `Person` and has no `Person` → `Role` lifting, [`relations.py`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/brain/extract/relations.py) needs deterministic `resolve.py` expiration (via `from_mention_id -> mention.entity_id`, leaving `028` `relation.status` untouched) before prior-context prompts are enabled (`BRAIN_RELATIONS_PRIOR_CONTEXT_ENABLED=false` default), and `decision_record` (`4.2`) needs point-in-time `context_snapshot`s proven `<= decided_at`.
- [`answer.py#L883-L1295`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/brain/answer/answer.py#L883-L1295) relies solely on pgvector cosine similarity + word-boundary alias matches (`ALIAS_MIN_CHARS = 3`), with no Postgres `tsvector`/GIN lexical search, no `answer_trace` budget-drop diagnostics, and needs post-trim/post-compression citation binding + bounded parallel `_map_points()` for global thematic queries (`5.4`).
- [`apps/web/app/api/`](https://github.com/u2giants/theoracle/tree/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/web/app/api) has no MCP endpoint (the old Oracle 1 `/api/mcp/mcp` was removed in `#398`), though [`docs/agents/11-intentional-quirks.md#L465-L480`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/docs/agents/11-intentional-quirks.md#L465-L480) preserves the house 5-tool lazy-registry contract.

---

## 6. Exact next steps

1. Open a fresh git worktree off `origin/main` and run `ai-task-gates start --class code`.
2. Read [`AGENTS.md`](https://github.com/u2giants/theoracle/blob/main/AGENTS.md), [`plan_context_layer_and_messy_stream_brain.md`](https://github.com/u2giants/theoracle/blob/main/plan_context_layer_and_messy_stream_brain.md) (STATUS first), and execute the **Lead launch prompt** at the bottom of the plan starting at **Step 1.1**.
   - *Gate:* Step 1.1 passes `cd apps/brain && uv run pytest tests/test_schema.py` (`test_migrate_runs_twice_without_error` and `test_all_tables_exist` green).
3. Proceed phase by phase (`1.1`–`9.2`), pausing at each cut point (`2.3`, `4.2`, `5.4`, `7.2`, `8.3`, `9.2`) to check drift, update STATUS with openable artifacts, tick [u2giants/theoracle#768](https://github.com/u2giants/theoracle/issues/768), and leave `- [ ] live proof` open until verified in production.

---

## 7. Constraints and gotchas in force

- **Repo rules:** [`AGENTS.md`](https://github.com/u2giants/theoracle/blob/main/AGENTS.md), [`docs/agents/13-deployment.md`](https://github.com/u2giants/theoracle/blob/main/docs/agents/13-deployment.md). Never push directly to `main`; `u2giants/theoracle` has `allow_auto_merge: false`, so wait for required CI checks and merge with `gh pr merge <pr> --merge --delete-branch`.
- **Schema rules:** Add new `cmap` tables ONLY in `apps/brain/brain/sql/046..053_*.sql` AND add every table to `EXPECTED_TABLES` in [`test_schema.py`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/tests/test_schema.py). Never narrow widened `CHECK` constraints.
- **Prompt guard:** Every new prompt in `apps/brain/brain/prompts/` must pass [`test_prompts.py`](https://github.com/u2giants/theoracle/blob/e3ef5584dd31e8228131b75555ab5cf69b5bfe48/apps/brain/tests/test_prompts.py).
- **Coolify deploy safety:** Always drain via `PUT /worker/drain` (`{"draining": true}`), wait for `active_total == 0`, deploy pinned `BRAIN_IMAGE_TAG=<sha>`, verify `/health`, then undrain.
- **Public repo boundary:** Synthetic test fixtures only; zero real messages, hardcoded staff emails in new SQL/docs (initial roster seeds dynamically at runtime via `BRAIN_INTAKE_INITIAL_ROSTER` / `PUT /intake/roster/{employee_id}`), credentials, or LAN IPs in files or issues.

---

## 8. Access and environment

- **Repo:** `https://github.com/u2giants/theoracle` (`gh` authenticated as `u2giants`).
- **Web / Brain / DB:** Vercel `prj_rP6Jlima7iK1paffEPhLqxlswGsC` ([`https://oracle.designflow.app`](https://oracle.designflow.app)); Coolify `oracle-brain` (`uge6pfm4qapktivto4981mtg`, [`https://oracle-brain.designflow.app`](https://oracle-brain.designflow.app)); Oracle Supabase Postgres (`cmap`, 1Password item `qcuyabwseaptvuzvtjejffi2ou`).
- **1Password (`vibe_coding` vault — item IDs only, never values):**
  - Prod Postgres session pooler: `qcuyabwseaptvuzvtjejffi2ou` (`oracle_session_pooler`)
  - Coolify deploy token: `u3aqw63jqnkmnziip3gp5hwb5m`
  - Brain shared token: `4lm6bpl7bc25lqne4meumwcd2a` (`BRAIN_SHARED_TOKEN`)
  - OpenRouter key: `62ieeyycs4ierflalbbbt5pq5i`
  - Straitly key: `pwgjqcigt4mzv7lzmom2ocvrki`
  - New Phase 7 secret to add via `secrets-to-1password`: `ORACLE_MCP_TOKEN`

---

## 9. Open questions and risks

- **Non-blocking defaults:** Listed in Section 0 (roster start set loaded at runtime via `BRAIN_INTAKE_INITIAL_ROSTER` / admin UI, v1 constitution wording, initial external MCP clients).
- **Technical risks & mitigations:** Covered in `plan_context_layer_and_messy_stream_brain.md` §13 (kill-switches `BRAIN_INTAKE_COLLECT_ENABLED=false`, `BRAIN_RELATIONS_PRIOR_CONTEXT_ENABLED=false`, `BRAIN_PROACTIVE_JOBS_ENABLED=false`, `BRAIN_PROCESS_MINING_ENABLED=false`, `ORACLE_MCP_TOKEN` unset/503, `BRAIN_INTAKE_MAX_USD` cap, H1 citation validator rejecting non-chunk citations + `kept[4]`/`kept[5]` post-compression binding, additive SQL migrations `046`–`053` landed PR-by-PR with populated replay proof, hard Phase 9 pre-coding `>= 30`-case gate).
- **Dated decision log:** Initial plan authored `2026-12-01` under [u2giants/theoracle#768](https://github.com/u2giants/theoracle/issues/768); revised `2026-12-01` after 18 additional references, 2-round Codex (`gpt-6.2-astra`, `medium`) consensus (`APPROVE_WITH_REVISIONS`, `PR #770`), and 2-round Muse Spark (`muse-spark-1.3-contributor`) consensus (`VERDICT: APPROVE`).
