---
issue: 768
status: OPEN
owner: docs/wrap-up-phase0-768
---

# Handoff — Context Layer & Messy-Stream Company Brain (Phase 0 Shipped, Ready for Step 1.1)

Written `2026-12-01 8:31 PM EST` (`2026-12-02T0131Z`) on `edge-dev` by Antigravity session `aabdbba6` for Albert Hazan.  
Tracking issue: [u2giants/theoracle#768](https://github.com/u2giants/theoracle/issues/768).  
Authoritative build plan (read its `STATUS` table first): [`plan_context_layer_and_messy_stream_brain.md`](https://github.com/u2giants/theoracle/blob/main/plan_context_layer_and_messy_stream_brain.md).  
Successor rule: delete this file only when every phase in [`plan_context_layer_and_messy_stream_brain.md`](https://github.com/u2giants/theoracle/blob/main/plan_context_layer_and_messy_stream_brain.md) is merged to `main`, live-verified in production, and issue `#768` is closed.

---

## 0. ⚠️ BUSINESS DECISIONS ONLY THE OWNER CAN MAKE

**Nothing blocks Step 1.1.** Every item below has a safe default so the next session executes Phase 1 immediately without asking Albert for permission.

### Recoverable defaults (surface only if Albert asks to adjust)

1. **Initial continuous-intake staff roster (`Step 1.1`):** Seeded dynamically at runtime (never in public SQL migrations) with the 4 employees authorized under `#607` (Jessica Cortazar, Carlos Corral, Ilona Kereki, Laura Arevalo).
   - *Recommendation:* Keep those 4 as the starter roster; admins can toggle additional staff anytime on `/map/sources` after Step `1.3` ships.
2. **Starter wording of the 1-page Company Constitution (`Step 6.1`):** Seeded v1 from POP Creations' existing authoritative executive walkthroughs (`<= 1,000` tokens).
   - *Recommendation:* Ship v1 drafted from existing authoritative sources and let Albert edit directly on `/map/constitution`.
3. **First external MCP clients receiving `ORACLE_MCP_TOKEN` (`Step 7.1`):**
   - *Recommendation:* Store `ORACLE_MCP_TOKEN` in 1Password `vibe_coding` via `secrets-to-1password` for Claude, ChatGPT, Copilot, and Antigravity once Phase 7 deploys.

### Already settled — do NOT re-ask

- **2026-12-01 (Albert, verbatim):** *"We don't have, nor can we build a hand kept wiki. We will have to continue building out the system's knowledge from messy emails, Microsoft teams chats, clickup activity, and chats directly with employees."* — Never require manual SOP authoring or a Notion hub.
- **2026-12-01 (Albert):** Direct OpenAI routing for `GPT-6 Luna` (`openai/*`) + consolidated OpenRouter Decisions routing on `liquid/d1.3-ultra` + complete retirement of `scaledown.ai` (shipped live in `PR #772` & `PR #774`).
- **2026-10-27 (Albert):** No per-fact approval queue; permissions stay login + `is_admin` + `can_correct` + read-only `ORACLE_MCP_TOKEN`; FalkorDB stays rebuildable from Postgres `cmap`.
- **2026-11-16 (Albert):** Weekly Monday briefings (`#520` I4) stay deferred; order-to-ship lead times and late shipments are `#520` J1's first metric feed.
- **2026-11-18 & 2026-11-19 & 2026-11-23 (Albert, `#607` L1/L9):** No frontier models in bulk message-stream processing; exact verbatim quotes stay locked for message-derived facts.
- **2026-11-20 (Owner rule):** No automated wait, retry backoff, lease, or hold may exceed 30 minutes (`<= 1800`s).

---

## 1. What this application is

The Oracle ([`u2giants/theoracle`](https://github.com/u2giants/theoracle)) is the Company Map for POP Creations / Spruce Line. It ingests company documents, flowcharts, meeting transcripts, ClickUp tasks, Microsoft Teams chats, emails, and direct employee interviews into a structured knowledge map, answers employee questions with verbatim source citations, and interviews staff over Teams to fill gaps.

- **Web (`apps/web`):** Next.js 16 on Vercel ([`https://oracle.designflow.app`](https://oracle.designflow.app)), proxying `/api/brain/*` to `apps/brain` and hosting Teams/Recall webhooks.
- **Brain (`apps/brain`):** Python 3.12 FastAPI + worker loop ([`worker.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/worker.py)) on Coolify service `oracle-brain` (`uge6pfm4qapktivto4981mtg`, [`https://oracle-brain.designflow.app`](https://oracle-brain.designflow.app)).
- **Database:** Oracle's own Supabase Postgres project (1Password `vibe_coding` item `qcuyabwseaptvuzvtjejffi2ou`, schema `cmap` — **not** `popcre/shared-db`), migrated from [`apps/brain/brain/sql/`](https://github.com/u2giants/theoracle/tree/main/apps/brain/brain/sql), plus rebuildable FalkorDB `company` graph ([`project.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/graph/project.py)).

---

## 2. What we set out to do this session, and why

1. Synthesize 25 external references (articles, repos, whitepapers, uploaded Springer workflow PDF `978-3-031-11089-4_9.pdf`) for POP Creations' no-wiki messy-stream environment, debate the architecture in 2 adversarial rounds with Codex (`gpt-6.2-astra`) and Muse Spark (`muse-spark-1.3-contributor`), and publish [`plan_context_layer_and_messy_stream_brain.md`](https://github.com/u2giants/theoracle/blob/main/plan_context_layer_and_messy_stream_brain.md) (`#768`, Phases 1–9).
2. Fix direct OpenAI routing for `openai/*` (`gpt-6-luna`) and benchmark + consolidate high-volume classification/gating onto OpenRouter `liquid/d1.3-ultra` while completely retiring `scaledown.ai` (Phase 0, Steps `0.1` + `0.2`).

---

## 3. Current state — what is true right now

Verified live on `main` commit [`41712719`](https://github.com/u2giants/theoracle/commit/41712719d287849ec4325dae6dc300e60ae8a7ef) (2026-12-01 8:10 PM EST):

- **Phase 0 (`0.1` + `0.2`) is SHIPPED AND LIVE IN PRODUCTION:**
  - **Step `0.1` (`✅ done`):** [`PR #772`](https://github.com/u2giants/theoracle/pull/772) ([`0b881a56`](https://github.com/u2giants/theoracle/commit/0b881a56fe8889a17a935f7a50dbfd46cbd85735), CI `46780189344`, Coolify deployment `hj0qf9i4xvvyc631sr5mlgq1`) routed all `openai/*` models directly through `OPENAI_API_KEY`/`BRAIN_OPENAI_API_KEY` in [`llm.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/llm.py) with `reasoning` -> `reasoning_effort` and `max_tokens` -> `max_completion_tokens` translation.
  - **Step `0.2` (`✅ done`):** [`PR #774`](https://github.com/u2giants/theoracle/pull/774) ([`41712719`](https://github.com/u2giants/theoracle/commit/41712719d287849ec4325dae6dc300e60ae8a7ef), `Brain CI` `46784011913` — 885 pytest + ruff + Playwright `map.spec.ts` green, `Brain image` `46784745860` green, Coolify deployment `dvppoiy1zyevczz36lydssno` `finished` / `running:healthy`):
    - Added [`apps/brain/brain/decisions.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/decisions.py) (`BRAIN_DECISION_MODEL=liquid/d1.3-ultra`, OpenRouter `/api/alpha/decisions`, `openrouter-call` telemetry, retry on 429/5xx).
    - Wired Decisions into [`extract/flat.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/extract/flat.py), [`function_assign.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/function_assign.py), [`intake/gate.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/gate.py), [`interview/inbound.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/interview/inbound.py), [`interview/profile.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/interview/profile.py), and [`read/dates.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/read/dates.py) (`noul` threshold `0.35`).
    - Completely removed `scaledown.ai` code and Coolify env values (`answer.py` `_compress_passages()` is now verbatim passthrough; `meetings/sweep.py` `summarize()` uses `flat` seat).
    - Live production checks passed `2026-12-01 8:10 PM EST`: `GET https://oracle-brain.designflow.app/health` returned `200 OK` (`{"ok":true,"db":true,"graph":true}`), and `GET https://oracle-brain.designflow.app/models` (with `X-Brain-Token`) confirmed `"decision_model": "liquid/d1.3-ultra"` and zero `scaledown_enabled`.
- **Plan docs & credentials docs updated:** [`plan_context_layer_and_messy_stream_brain.md`](https://github.com/u2giants/theoracle/blob/main/plan_context_layer_and_messy_stream_brain.md), [`docs/agents/12-credentials-and-environment.md`](https://github.com/u2giants/theoracle/blob/main/docs/agents/12-credentials-and-environment.md), and [`docs/decisions/2026-12-01-consolidate-d13-ultra-retire-scaledown.md`](https://github.com/u2giants/theoracle/blob/main/docs/decisions/2026-12-01-consolidate-d13-ultra-retire-scaledown.md) are updated and shipped in this wrap-up PR.
- **Not started (`⬜ open`, next session starts cleanly at Step 1.1):** All 24 feature steps `1.1`–`9.2` in [`plan_context_layer_and_messy_stream_brain.md`](https://github.com/u2giants/theoracle/blob/main/plan_context_layer_and_messy_stream_brain.md). Latest SQL migration on `main` is [`045_worker_drain.sql`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/sql/045_worker_drain.sql); next free migration is **`046`** (plan allocates `046`–`053`).

---

## 4. Everything we tried that did NOT work

1. **Testing `liquid/d1.3-ultra` on `/api/alpha/extractions` and on high-precision tasks:**
   - `/api/alpha/extractions` returned `HTTP 400` (`liquid/d1.3-ultra` only serves `/api/alpha/decisions` `choice`/`noul` questions). Using a `noul` pre-screen in `dates.py` solved document-date cost without an extraction endpoint.
   - Decision models scored poorly on `contradictions` recall (`3/16`–`5/16`), entity merge safety (`15–25%` critical false merges), and answer `H1` grounding (`5/8`–`6/8`). Keep those on generative seats (`gpt-6-luna` / `claude-haiku-5.5`).
2. **`scaledown.ai` live reliability and accuracy:**
   - Live benchmark hit `ReadTimeout` (`15s`), `429`, `504` gateway timeouts, and 53.3% `intake_gate` accuracy on OpenRouter ScaleDown. Fully retired via `PR #774`.
3. **OpenAI direct routing parameter mismatch on `gpt-6-luna`:**
   - Sending OpenRouter `{"reasoning": {"effort": "low", "exclude": true}}` and `max_tokens` to `https://api.openai.com/v1` caused HTTP 400s until [`llm.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/llm.py) translated `reasoning` -> `reasoning_effort` and `max_tokens` -> `max_completion_tokens` (`PR #772`).
4. **Coolify API network & delete quirk:**
   - Coolify public IP timed out from `edge-dev`; use the tailnet endpoint (`100.66.37.58:8000/api/v1`) or live HTTPS endpoints.
   - Coolify API token (`u3aqw63jqnkmnziip3gp5hwb5m`) returns `HTTP 403` on `DELETE /applications/{uuid}/envs/{env_uuid}`, so legacy non-preview ScaleDown env keys were cleared to blank `""` via `PATCH /envs` (and ignored cleanly by `SettingsConfigDict(extra="ignore")`). Preview env rows on Coolify still contain legacy null/unused ScaleDown placeholders; ignore them or clear via Coolify UI if desired.
   - Public `/models` expects header `X-Brain-Token` (not `Authorization: Bearer`).
5. **Pre-existing Playwright `map.spec.ts` test #5 flake & Reddit HTTP 403:**
   - `tests/map.spec.ts:252` had one transient 5s timeout flake on `3a9b8de2` that passed cleanly on job rerun (`46784011913`); both Reddit URLs returned HTTP 403 and were resolved via web search summaries.
6. **Rejected architectural options (Codex + Muse Spark consensus — do NOT re-introduce):**
   - Hand-kept wikis/Notion, FalkorDB `GraphRAG-SDK`, nightly Dreaming (`playbook_candidate`/`dream_run`), runtime `decompose.py`, default-on prior-context prompts before offline precision audit, staff emails in `046` public SQL, building `053`/Phase 9 before `047` proves `>= 30` qualifying cases (`>= 14` days coverage or reconciled export), `flat` fallback on `glossary_drift`, mutating `028`-owned `relation.status` during `resolve.py` expiration, `pm4py`/XES/LTL bloat, and per-doc RBAC.

---

## 5. Root causes and key findings

- `OpenRouter` Decisions (`/api/alpha/decisions`) gives single-forward-pass calibrated probabilities (`choice` and `noul`) with zero generated completion tokens and `<300ms` latency, replacing `scaledown.ai` reliably on every routing/gating/pre-screen task without extra vendor dependencies.
- [`worker.py#L348-L351`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/worker.py#L348-L351) still only runs `intake_ingest`; ClickUp ([`clickup.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/clickup.py)), Teams chats ([`graph_chats.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/graph_chats.py)), and Graph mail ([`graph_mail.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/graph_mail.py)) remain manual CLI collectors until Phase 1 (`1.1`–`1.3`) ships.
- `answer.py` `_compress_passages()` previously stripped details through ScaleDown and now returns retrieved passages verbatim inside `_assemble_context` token budgets; Step `5.4` adds strict `kept[4]`/`kept[5]` post-trim citation binding + bounded parallel `_map_points()` for global queries.

---

## 6. Exact next steps

1. Open a fresh git worktree off `origin/main` and declare `ai-task-gates start --class code`.
   - *Gate:* `git worktree list` shows the new isolated checkout and `ai-task-gates` records `code`.
2. Read [`AGENTS.md`](https://github.com/u2giants/theoracle/blob/main/AGENTS.md) and [`plan_context_layer_and_messy_stream_brain.md`](https://github.com/u2giants/theoracle/blob/main/plan_context_layer_and_messy_stream_brain.md) (`STATUS` table + Phase 1 spec). Confirm `Step 0.1` and `Step 0.2` are `✅ done` and start directly at **Step `1.1`** (`helper-ok`: delegate implementation to your smaller helper model, enforce its stop-and-ask trigger, never hardcode staff emails in `046` SQL).
   - *Gate:* `046` migration runs twice cleanly, every new table is added to `EXPECTED_TABLES` in [`test_schema.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/tests/test_schema.py), and `uv run ruff check . && uv run pytest tests/test_schema.py` passes in CI.
3. Proceed phase-by-phase (`1.1` -> `9.2`), pausing at cut points (`2.3`, `4.2`, `5.4`, `7.2`, `8.3`, `9.2`) to check drift, update the plan `STATUS` table with openable artifacts, tick [u2giants/theoracle#768](https://github.com/u2giants/theoracle/issues/768), drain Coolify before Brain deploys (`PUT /worker/drain` -> deploy pinned SHA -> verify `/health` -> undrain), and leave `- [ ] live proof` open until live-verified in production.
   - *Hard Phase 9 Gate:* Do NOT write `053_process_reality_and_conformance.sql`, `process_mining.py`, or `/map/flows` reality UI until `047` (`cmap.process_coverage`) proves in live/reconciled data that `>= 1` `(object_type, function_id)` slice has `>= 30` distinct complete qualifying cases AND (`>= 14` days coverage or reconciled timestamped export).

---

## 7. Constraints and gotchas in force

- **Branch & PR policy:** Never push directly to `main`; branch from `origin/main`, wait for `Brain CI` (`brain tests` + `company map browser test`), `PR check`, `Documentation health`, and `Brain image`, then merge with `gh pr merge <pr> --merge --delete-branch`. Sign all GitHub posts via `ai-gh-signature` (`Posted by ...`).
- **Docs policy:** Every new doc needs the 4-key frontmatter (`summary`, `kind`, `status`, `read-when`), and `docs/INDEX.md` must be regenerated with `ai-doc-health --repo . --fix-index` in the same commit. Never edit/delete another session's `HANDOFF.d/` file.
- **Database safety:** Oracle owns its own Supabase DB (`cmap`); use additive migrations `046`–`053` only, update `EXPECTED_TABLES` per PR, and never touch `028_source_versions.sql`-owned `relation.status`. Never commit real messages, staff emails, or credentials.

---

## 8. Access and environment

- **Repo:** [`u2giants/theoracle`](https://github.com/u2giants/theoracle) (`gh` as `u2giants`).
- **Production URLs:** Web [`https://oracle.designflow.app`](https://oracle.designflow.app) (Vercel `prj_rP6Jlima7iK1paffEPhLqxlswGsC`); Brain [`https://oracle-brain.designflow.app`](https://oracle-brain.designflow.app) (Coolify `uge6pfm4qapktivto4981mtg`).
- **1Password (`vibe_coding` vault — item IDs only, never values):**
  - Prod Postgres session pooler: `qcuyabwseaptvuzvtjejffi2ou`
  - Coolify deploy token: `u3aqw63jqnkmnziip3gp5hwb5m`
  - Brain shared token (`X-Brain-Token`): `4lm6bpl7bc25lqne4meumwcd2a`
  - OpenRouter key: `62ieeyycs4ierflalbbbt5pq5i`
  - Direct OpenAI key: inspect `vibe_coding` for Oracle OpenAI item when needed (already set in Coolify `oracle-brain` `OPENAI_API_KEY` / `BRAIN_OPENAI_API_KEY`)
  - Straitly key: `pwgjqcigt4mzv7lzmom2ocvrki`
  - Phase 7 new secret to create via `secrets-to-1password`: `ORACLE_MCP_TOKEN`

---

## 9. Open questions and risks

- **Kill-switches required on upcoming phases:** Keep `BRAIN_INTAKE_COLLECT_ENABLED=false`, `BRAIN_RELATIONS_PRIOR_CONTEXT_ENABLED=false`, `BRAIN_PROACTIVE_JOBS_ENABLED=false`, `BRAIN_PROCESS_MINING_ENABLED=false`, and `ORACLE_MCP_TOKEN` unset until each phase passes isolated verification.
- **Dated decision log:** `2026-12-01` — `#768` Phase 1–9 plan authored & debated (`PR #769`, `PR #770`, `PR #771`); `2026-12-01` — Direct OpenAI `openai/*` (`PR #772`) + OpenRouter `liquid/d1.3-ultra` consolidation & `scaledown.ai` retirement (`PR #774`, live on `oracle-brain` `41712719`).

---

## Self-audit (`session-docs-update` + `handoff-writer` completeness gate)

1. **Comprehensive enough that a stranger could continue without asking anything?** **Yes.** §0 clears all blocking questions (only recoverable defaults exist), §3 records exact landed `main` commits (`0b881a56`, `41712719`), CI run IDs, and Coolify state, §6 gives exact Step 1.1 start + `test_schema.py` gate, and all references use GitHub URLs + 1Password item IDs.
2. **Detailed enough to continue as effectively as this session?** **Yes.** §3, §4, and §5 record all model routing changes (`llm.py`, `decisions.py`, 6 callers, verbatim `_compress_passages()`), exact live `/health` & `/models` evidence, Coolify env/API quirks, and every rejected Codex/Muse design option.
3. **Every relevant detail included?** **Yes.** Background (§1), goals (§2), verified state (§3), failed attempts (§4), root causes (§5), numbered next steps + verification gates (§6), constraints (§7), access (§8), and risks/dated decisions (§9) all present; zero machine-local paths or secret values.
