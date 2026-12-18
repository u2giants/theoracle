---
issue: 1850
status: BLOCKED
owner: antigravity/task4-communities-function-timeouts-1850 (fcd03408)
---
# Handoff: Task 4 — `communities` and `function_assign` statement timeouts (#1850)

Written 5:36 AM EST Dec 18, 2026 (`2026-12-18T1036Z`), on `edge-dev`.

## 0. Business decisions only the owner can make

None — nothing in this workstream needs a business-meaning decision from Albert.

- **Already settled — do not re-ask:**
  - Never fix timeouts by only raising statement timeouts; diagnose with read-only `EXPLAIN` and fix the underlying query or index ([issue #1850](https://github.com/u2giants/theoracle/issues/1850), Dec 17 2026).
  - Production database scripts must never use the session pooler (port 5432); read via Supabase MCP or transaction mode (port 6543) ([AGENTS.md §12](https://github.com/u2giants/theoracle/blob/main/docs/agents/12-credentials-and-environment.md)).
  - All `oracle-brain` releases go through the release owner (Task 1), never self-deployed.
  - Mail permission/lineage invalidation (`mail_copies.invalidate_reports` / `require_current_report_inputs`) is a privacy-custody control and must not be bypassed or disabled without explicit scoping.

## 1. What this application is

The Oracle (`u2giants/theoracle`) is POP Creations / Spruce Line's Company Map: it ingests company documents, meetings, emails, Teams chats, and ClickUp data into a knowledge graph and answers employee questions with verbatim source quotes. It runs as a Next.js web app on Vercel (`apps/web`), a Python worker/API service on Coolify (`apps/brain`, service `oracle-brain`, image `ghcr.io/u2giants/theoracle-brain`), FalkorDB for the projected graph, and Supabase Postgres (pgvector) for durable storage.

- `function_assign` classifies text chunks into POP's 13 business functions (`cmap.function`) and rolls them up to `cmap.source_function` and `cmap.entity_function`.
- `communities` runs Leiden clustering per function bucket, writes hierarchical Level 0 / Level 1 / Level 2 reports (`cmap.community`), and vets open questions (`cmap.open_question`).

## 2. What we set out to do this session, and why

- **Goal:** Make `communities` and `function_assign` complete reliably on live data ([issue #1850](https://github.com/u2giants/theoracle/issues/1850), part of [#768](https://github.com/u2giants/theoracle/issues/768)).
- **Trigger:** Over five days up to 9:18 PM EST Dec 17 2026, `communities` failed 68 times and `function_assign` failed 93 times (95 by deploy time) on Postgres `canceling statement due to statement timeout`.
- **Done-when:** Both job kinds complete two runs in a row on live data without statement timeouts.

## 3. Current state — what is true right now

### Shipped and deployed live (all merged to `main` and released via Task 1)
1. **[PR #1860](https://github.com/u2giants/theoracle/pull/1860)** — merged to `main` at [`c14cf0cf`](https://github.com/u2giants/theoracle/commit/c14cf0cfeaa237b3d3ac14d25dca45c202385b04), deployed live at 11:28 PM EST Dec 17 2026:
   - Added [`085_extraction_function_prompt_chunk_index.sql`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/sql/085_extraction_function_prompt_chunk_index.sql) (`extraction_function_prompt_chunk_idx`, 62 MB, verified `indisvalid = true` live).
   - Added [`086_mention_resolved_id_entity_index.sql`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/sql/086_mention_resolved_id_entity_index.sql) (`mention_resolved_id_entity_idx`, 145 MB, verified `indisvalid = true` live).
   - Added `uuid_ranges()` in [`apps/brain/brain/db.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/db.py).
   - Rewrote `_pending_chunks`, `_aggregate_sources`, and `_aggregate_entities` in [`apps/brain/brain/function_assign.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/function_assign.py) (32-slice id-only anti-join + diff-only `origin='auto'` rollups preserving `origin='admin'` rows).
   - Rewrote `_load_entities` and `_load_edges` in [`apps/brain/brain/graph/project.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/graph/project.py) and `_load_content_hash_index`, `_entity_sources`, `_entity_vectors`, and `_level0_membership` in [`apps/brain/brain/graph/communities.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/graph/communities.py).
2. **[PR #1863](https://github.com/u2giants/theoracle/pull/1863)** — merged to `main` at [`51101052`](https://github.com/u2giants/theoracle/commit/5110105250053ae900254960f3bfe2ece71c9547) (fixes [#1862](https://github.com/u2giants/theoracle/issues/1862)), deployed live in the same 11:28 PM EST release:
   - Guarded `_aggregate_sources` diff deletions and fallback inserts with `NOT EXISTS` rechecks against `cmap.chunk_function` and `cmap.source_function` to prevent deleting concurrent intake assignments.
3. **[PR #1889](https://github.com/u2giants/theoracle/pull/1889)** — merged to `main` at [`6ad76bcb`](https://github.com/u2giants/theoracle/commit/6ad76bcbe82fa7ff021e4706fb7658299799e0ae), deployed live by Task 1 at 4:49:08 AM EST Dec 18 2026 (Coolify deployment `vsnqcxkphl64vlf4b8sjue3v`):
   - Cached fetched entity embeddings across function buckets inside `run_communities` (eliminated ~3.5x duplicate TOAST loads, cutting startup+Leiden+vectors from ~50 min to ~27 min) and raised `TOP_LEVEL_RESERVE` from `400` to `1000`.

### Verified live proof status
- **`function_assign`: PASS (5 consecutive live completions, 6th running cleanly, 0 DB timeouts):**
  1. `493e314f-4b34-4665-b57e-01b7da60a523`: 11:28:01 PM → 11:43:59 PM EST Dec 17 (958 s, attempt 1, `classified=450, sources=132,906, entities=338,852`).
  2. `708cae0c-aa14-4ce4-8e42-6d37e9677d43`: 02:39:16 AM → 02:43:10 AM EST Dec 18 (235 s, attempt 1, `classified=121, sources=133,465, entities=342,326`).
  3. `14786674-b8fd-4a8e-b700-5cbc7e0529f9`: 02:49:41 AM → 02:51:27 AM EST Dec 18 (106 s, attempt 1).
  4. `cad85447-9b49-4ed2-a034-09f145a87461`: 03:55:54 AM → 04:01:29 AM EST Dec 18 (334 s, attempt 1).
  5. `d930215e-dedb-4639-a89c-4a14415b1b63`: 04:03:29 AM → 04:06:32 AM EST Dec 18 (183 s, attempt 1).
- **`communities`: 0 database statement timeouts across 5 live attempts, but BLOCKED from completing 2/2 live runs by a separate mail-invalidation bug:**
  - Before our fix: 100% of runs died at 6–8 min on `canceling statement due to statement timeout`.
  - After our fix: **zero** statement timeouts across 5 consecutive attempts (`0399f4f9` attempts 1–3, `6f168dea` attempts 1–2). Live `EXPLAIN (ANALYZE, BUFFERS)` verified `_pending_chunks` 1/32nd slice at `937 ms` (using `extraction_function_prompt_chunk_idx`) and `_load_content_hash_index` 1/32nd slice using `mention_resolved_id_entity_idx` on both `fm` and `tm`.
  - **Active blocker preventing 2/2 live `done` runs of `communities`:** Every ~30–35 minutes during normal `intake_collect` email delta syncs, [`mail_copies.invalidate_reports`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/mail_copies.py#L315-L333) fires 5–6 times (`cmap.rights_version` advanced `5559` at 3:53:21 AM EST → `5565` at 4:26:05 AM EST → `5570` at 5:01:11 AM EST). Each call:
    1. Increments `cmap.rights_version`, causing every in-flight `communities` run (~27 min startup+Leiden + LLM report time) to abort at `commit_report()` with `mail permissions changed during report generation` (`6f168dea` attempts 1 & 2) or `could not obtain lock on row in relation "rights_version"` (`0399f4f9` attempt 3), and
    2. Globally wipes **all** `cmap.community` rows (`SET title = NULL, report_md = NULL, findings = NULL, content_hash = NULL, incomplete = true`), erasing all previously built L0/L1/L2 reports (e.g. wiping all 1,613 fresh `graph_version = 597` L0 reports at 3:53 AM EST) so the next run must start over from zero and gets interrupted again on the next 30-minute delta.

## 4. Everything we tried that did NOT work

1. **Rewriting `_pending_chunks` with `WITH pending AS MATERIALIZED (...)` without a `(prompt_hash, chunk_id)` index or UUID slicing:** Still timed out (>25 s) because `extraction_chunk_id_stage_prompt_hash_key` leads with `chunk_id` (208 MB across all stages) and `Merge Anti Join` scanned all 1.42 M extraction entries with visibility-map misses. Adding `085_extraction_function_prompt_chunk_index.sql` + 32-slice id-only scan cut each slice to `937 ms`.
2. **Slicing `_aggregate_sources` by `ch.source_id`:** Slow (`9.73 s` for 1/16th) because `chunk_id_source_unique` leads with `id`, not `source_id`. Slicing by `ch.id` / `cf.chunk_id` used the leading key cleanly (`3.18 s` cold, ~0.3 s warm).
3. **Fetching `_entity_vectors` as `embedding::real[]` instead of `embedding::text`:** Measured slower on cold TOAST reads (`11.76 s` vs `0.83 s` warm for 5,000 rows); keeping `embedding::text` in 2,500-ID batches worked reliably with zero timeouts.
4. **Per-bucket `_entity_vectors` without cross-bucket caching (PR #1860):** Eliminated DB timeouts, but multi-function entities appeared in ~3.5 buckets on average, reloading ~600k TOAST embeddings (~30 min). Fixed in PR #1889 with an in-run `vector_cache`.
5. **Keeping `TOP_LEVEL_RESERVE = 400`:** Too small for 13 Level-1 function rollups + Level 2 after a full L0 wipe; `0399f4f9` attempts 1 and 2 hit `BRAIN_MAX_FRONTIER_CALLS_PER_JOB` mid-Level 1. Fixed in PR #1889 (`TOP_LEVEL_RESERVE = 1000`).

## 5. Root causes and key findings

- **Database compute envelope (live):** `shared_buffers = 1 GB`, `work_mem = 7 MB`, role `statement_timeout = 2 min`, disk-bound IOPS, and `cmap.mention` (2.8 GB heap + 24 GB TOAST), `cmap.chunk` (929 MB heap + 3 GB TOAST), `cmap.entity` (276 MB heap + 1.85 GB TOAST) had 30–70% dirty visibility-map pages. Any whole-corpus `HashAggregate` or unindexed lookup into `mention`/`entity` spilled to disk and hit the 2-minute timeout.
- **Unrelated `project` timeout observed (out of scope for #1850):** `project` (`0c31e6c9`, `078d3543`) hit the 2-minute timeout on fresh container starts inside `recompute_relation_status(conn)` ([`project.py#L541`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/graph/project.py#L541)), not in `_load_entities`/`_load_edges`.
- **Active blocker on `communities` live completion:** [`apps/brain/brain/intake/mail_copies.py#L315-L333`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/mail_copies.py#L315-L333) (`_invalidate_item_sources` → `invalidate_reports`) and [`apps/brain/brain/intake/collect.py#L1849-L1850`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/collect.py#L1849-L1850) globally increment `cmap.rights_version` and clear all `cmap.community` rows on every routine deleted/moved email copy detected during the 30-minute delta sync.

## 6. Exact next steps

1. **Resolve the `mail_copies.invalidate_reports` global-wipe / `rights_version` churn** (under a dedicated mail-lineage/permissions task or with explicit privacy-boundary design):
   - Determine why `invalidate_reports` fires 5–6 times every 30-minute delta (`rights_version` jumped 5559 → 5565 → 5570 between 3:53 AM and 5:01 AM EST Dec 18): inspect which withdrawn `intake_item`s triggered `_invalidate_item_sources` / `collect.py:1850`, and whether they even belong to a `map_eligible` `cmap.source` cited by any `cmap.community` row.
   - Scope invalidation (preserving full mail-custody safety — never weakening privacy boundaries!) so routine removal of a non-map-eligible or unreferenced email does not wipe all 2,800 unrelated `cmap.community` reports or abort in-flight `communities` runs every 30 minutes.
   - *Verification gate:* You'll know it worked when `cmap.rights_version` no longer increments 5–6 times per routine 30-minute delta for unreferenced/non-map-eligible mail, and stored `cmap.community` rows retain their `content_hash` across routine deltas.
2. **Complete the remaining live proof for `communities` on [#1850](https://github.com/u2giants/theoracle/issues/1850):**
   - After Step 1 is released through Task 1, verify `communities` completes **two consecutive `state = 'done'` runs** on live data (via read-only port 6543 query on `cmap.job WHERE kind = 'communities'`).
   - *Verification gate:* Two consecutive `communities` rows in `cmap.job` with `state = 'done'` and `error = ''` (alongside the already-verified 5+ consecutive `function_assign` `done` runs), plus `level IN (0, 1, 2)` populated in `cmap.community`.
3. **Close [#1850](https://github.com/u2giants/theoracle/issues/1850) and retire this handoff file:**
   - Check off `- [x] live proof` on [#1850](https://github.com/u2giants/theoracle/issues/1850), close [#1850](https://github.com/u2giants/theoracle/issues/1850), and delete this `HANDOFF.d/` file in the closing PR per the successor rule.

## 7. Constraints and gotchas in force

- **Never connect scripts to port 5432** (session pooler is reserved for `oracle-brain`'s 13-slot pool). Always replace `:5432/` with `:6543/` and use `psycopg.connect(url, prepare_threshold=None)`.
- **Never deploy `oracle-brain` directly.** All Brain releases go through Task 1 (release owner) after `brain tests` and `Brain image` on `main` are green.
- **No staff names or email content in public GitHub** (issues, PRs, commits, handoffs).
- **Quote all human-facing times in EST/EDT.**
- **Advisory review findings:** PR #1863 generated advisory notes on microsecond concurrent-intake races (review-fixer PRs #1874–#1888 already handled queue items). Remember owner ruling 2026-12-07: fix only Blocking findings, never add new machinery for Notes.

## 8. Access and environment

- Repo: `https://github.com/u2giants/theoracle`, default branch `main` (head `6ad76bcbe82fa7ff021e4706fb7658299799e0ae` at handoff time).
- Live Postgres connection string: 1Password vault `vibe_coding`, item `qcuyabwseaptvuzvtjejffi2ou`, field `oracle_session_pooler` — MUST replace `:5432/` with `:6543/` before connecting. Never print or commit the value.
- Local tests: Postgres + pgvector tests run via `ai-codex-exec --pg --pg-extensions vector`; full FalkorDB + Postgres suite runs in GitHub Actions [`brain-ci.yml`](https://github.com/u2giants/theoracle/blob/main/.github/workflows/brain-ci.yml).
- Coolify Brain deploy target: `oracle-brain`, live tag `6ad76bcbe82fa7ff021e4706fb7658299799e0ae` (managed by Task 1).

## 9. Open questions and risks

- **Risk (2026-12-18):** Until `mail_copies.invalidate_reports` stops globally wiping all `cmap.community` reports every ~30 minutes, `communities` cannot finish a full rebuild even though all DB statement timeouts are fixed.
- **Risk (2026-12-18):** `communities` startup+Leiden+vectors currently takes ~27 min on live data (down from ~50 min). If further speedup is desired later, `_load_entities` and `_entity_sources` scan the same `mention -> chunk -> source` slices back-to-back and could share a single pass.
- **Separate observation (2026-12-18):** `project` still hits the 2-minute timeout on cold container starts in `recompute_relation_status`; tracked separately from #1850.
