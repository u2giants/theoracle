---
issue: 3324
status: OPEN
owner: antigravity/oracle-v4-post-cutover
---

# Oracle v4 Post-Cutover: 6-Month Unstructured History Bridge, Worker Cleanup, and Final Closure (#3324)

Written 2027-01-01 7:50 AM EST by Antigravity on `edge-dev` (Lead Implementation Coordinator for [#3324](https://github.com/u2giants/theoracle/issues/3324)).
Repository: <https://github.com/u2giants/theoracle> (public — no company text, employee names, emails, private IDs, concrete IPs, or secrets).

---

## 0. Business decisions only the owner can make

**Put the blocking business decision below to Albert in ONE message before starting the historical evidence bridge** (technical bug fixes in Steps 1–2 of §6 require no owner decision and can start immediately).

### Blocking the 6-month unstructured history bridge (Step 3 of §6)

1. **Copy the retained 6 months of unstructured history (documents, passages, emails, Teams chats, ClickUp tasks, and existing search vectors) into the new `ops` operational evidence store with zero AI spend, and turn on forward-only obligation tracking for new incoming messages?**
   - **What this changes:** Today, Oracle v4 answers from all structured POP master records (`188,085` nodes, `305,387` events, `134,416` edges, `5,454` findings), while the 6 months of retained unstructured data (`171,449` sources, `1,481,610` chunks with `1,279,308` existing vectors, and `229,613` collected messages) are preserved safely in Ashburn Postgres and DigitalOcean Spaces but are not yet readable by the new `ops` answer engine. A one-time database copy bridges those retained items and vectors into `ops.evidence_item` / `ops.evidence_span` / `ops.sheet_row` at `$0` AI cost, preserving every privacy/visibility rule; wiring incoming messages to the `ops` obligation queue tracks future commitments forward without re-reading old email.
   - **Choices:** **(A) Yes (Recommended)** — run the zero-AI-cost database copy into `ops` and turn on forward-only obligation tracking for newly arriving messages; **(B) No — structured records plus new incoming traffic only** (leave older unstructured history archived in staging tables and searchable only if needed later).
   - **Blocks:** Step 3 of §6 (historical unstructured coverage in `/answer` and `/api/mcp`). Does **not** block the technical worker cleanup (Step 1) or review-finding checks (Step 2).

### Non-blocking / later owner decision (already tracked — do NOT rush)

2. **Permanent deletion of the retired Oracle Supabase project ([#3326](https://github.com/u2giants/theoracle/issues/3326)):** Albert answered Q47 on 2027-01-01 to downgrade it to the lowest possible Pro compute size and keep it intact for now. Wait for Albert to say when to delete it permanently before closing `#3326`.

### Already settled — do NOT re-ask

- **2027-01-01 (Q47 on [#3326](https://github.com/u2giants/theoracle/issues/3326#issuecomment-8280995853)):** Downgrade the retired Oracle Supabase project to the lowest Pro instance size (`ci_micro`, ~$10/mo) and do **not** delete it yet. Executed live and verified on 2027-01-01.
- **2026-12-31 (Stage 5.3 trial in [2026-12-31-ops-four-arm-trial.md](https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/2026-12-31-ops-four-arm-trial.md)):** Do **not** spend `$700–$1,200` re-reading 6 months of historical emails with LLMs for obligation extraction. Arm C (POP master spine + open/closed stage findings + structured edges + hybrid evidence retrieval, with forward-only obligation tracking) scored `44/44 (100.0%)` blind.
- **2026-12-31 (Stage 7B in [#3358](https://github.com/u2giants/theoracle/issues/3358)):** All 15 Oracle v4 AI seats are benchmarked, logged in [evals/bakeoffs/](https://github.com/u2giants/theoracle/tree/main/evals/bakeoffs), and locked in POP Admin (`u2giants/central_admin`). Never hardcode model routes in Oracle code.
- **2026-12-13 & 2026-12-24 ([docs/owner-rulings.md](https://github.com/u2giants/theoracle/blob/main/docs/owner-rulings.md)):** Raw colleague email, Teams chat/files, and private ClickUp task/file contents are **never** shown to any user role; only non-raw operational citations are allowed. The employee interview bot stays **off** (`BRAIN_INTERVIEW_ENABLED=false`) until explicitly lifted on [#604](https://github.com/u2giants/theoracle/issues/604).
- **2026-12-23 ([docs/owner-rulings.md](https://github.com/u2giants/theoracle/blob/main/docs/owner-rulings.md)):** Keep OpenRouter zero-data-retention (ZDR) routing enabled per model wherever a no-retention host exists, without disabling embeddings or breaking functionality.
- **2026-12-30 ([docs/owner-rulings.md](https://github.com/u2giants/theoracle/blob/main/docs/owner-rulings.md)):** Never future-date checks that can run manually now; the sole exception is watching live traffic on retired routes for **1–2 working days** before final route removal/closure.

---

## 1. What this application is

The Oracle (<https://oracle.designflow.app>) is POP Creations / Spruce Line's internal operational Company Brain. It helps staff and leadership answer operational questions about products, Samples, licensing stages (`concept approval`, `PPS approval`, `pre-production approval`, `production approval`), `buyer approval`, `Sales order` / `Production PO` status, ClickUp tasks, delays, and company rules, and serves internal AI tools via read-only MCP (`/api/mcp/mcp`).

- **Application repository:** <https://github.com/u2giants/theoracle> (single long-lived branch: `main`).
  - Web app: [apps/web](https://github.com/u2giants/theoracle/tree/main/apps/web) (Next.js 16, React 19, TypeScript, Zod) deployed automatically to Vercel on `main`. Direct Microsoft Entra OIDC SSO (PKCE `S256`).
  - Brain service: [apps/brain](https://github.com/u2giants/theoracle/tree/main/apps/brain) (Python 3.12 FastAPI + background worker) built into `ghcr.io/u2giants/theoracle-brain` and deployed on Coolify (`hetz`) as two split containers: `oracle-api` (`BRAIN_RUN_MODE=api`) and `oracle-worker` (`BRAIN_RUN_MODE=worker`).
  - New operational brain package: [apps/brain/ops](https://github.com/u2giants/theoracle/tree/main/apps/brain/ops) (strict `mypy`, walled `ops` Postgres schema, restricted `oracle_ops` DB role, zero imports from legacy GraphRAG modules).
- **Database & storage:** Dedicated 16 GB Hetzner Cloud Ashburn Postgres 18.7 host (`oracle-db-ash-1`, provisioned via <https://github.com/u2giants/ansible>) connected to `hetz` over a free `<1 ms` Hetzner Private Network (public port `5432` closed). Encrypted `pgBackRest` backups run to DigitalOcean Spaces (`repo1`) and Synology SFTP (`repo2`). Document blobs live in DigitalOcean Spaces (`SpacesStorage`).
- **Central model configuration:** <https://github.com/u2giants/central_admin> (POP Admin AI Settings). Oracle resolves all 15 AI seats dynamically from POP Admin.
- **Company business rules:** <https://github.com/popcre/shared-db> ([docs/business-rules/standard-terms.md](https://github.com/popcre/shared-db/blob/main/docs/business-rules/standard-terms.md)). Oracle reads `shared-db`, DesignFlow (`dflow_prod`), and ColdLion (`coldlion`) strictly read-only.

---

## 2. What we set out to do this session, and why

We executed the full **Oracle v4 — Greenfield Operational Brain & Dedicated Ashburn Postgres** program ([plan_oracle_greenfield_operational_brain.md](https://github.com/u2giants/theoracle/blob/main/plan_oracle_greenfield_operational_brain.md), parent issue [#3324](https://github.com/u2giants/theoracle/issues/3324), 13 sub-issues [#3325](https://github.com/u2giants/theoracle/issues/3325)–[#3332](https://github.com/u2giants/theoracle/issues/3332), [#3358](https://github.com/u2giants/theoracle/issues/3358), [#3368](https://github.com/u2giants/theoracle/issues/3368)–[#3371](https://github.com/u2giants/theoracle/issues/3371)) from end to end to replace Company Map v3's 48 root architectural defects ([oracle_brain_broken.md](https://github.com/u2giants/theoracle/blob/main/oracle_brain_broken.md)), eliminate the `12.3 GiB` RAM consumption of legacy GraphRAG + FalkorDB on `hetz`, migrate off hosted Supabase Postgres/Auth/Storage onto dedicated Ashburn Postgres + DigitalOcean Spaces + direct Microsoft Entra SSO, benchmark every Oracle v4 AI seat, prove `ops` live end to end, and decommission FalkorDB and retired `cmap` GraphRAG tables.

Albert invoked `/wrap-up` after `/fresh-session` advised moving follow-up work to a fresh context window.

---

## 3. Current state — what is true right now

### Live production & completed stages (verified on `main` at [`d05ebd96`](https://github.com/u2giants/theoracle/commit/d05ebd9620b516e574998d873baed93f3bec8a2a))

- **12 of 13 stage sub-issues are CLOSED with live proof:** `#3325`, `#3327`, `#3328`, `#3329`, `#3330`, `#3331`, `#3332`, `#3358`, `#3368`, `#3369`, `#3370`, `#3371`. Coordinator ledger: [#3324 comment](https://github.com/u2giants/theoracle/issues/3324#issuecomment-8267749008).
- **Stage 2 ([#3326](https://github.com/u2giants/theoracle/issues/3326)) is live-cutover complete and kept open ONLY for eventual deletion of the retired Supabase project:** Ashburn Postgres 18.7, DigitalOcean Spaces (`155,482 + 12` delta blobs SHA-256 verified), direct Microsoft Entra OIDC, and `oracle-api`/`oracle-worker` split are live in production. Per Albert's Q47 ruling on 2027-01-01 ([#3326 comment](https://github.com/u2giants/theoracle/issues/3326#issuecomment-8280995853)), the retired Oracle Supabase project was downgraded from `ci_large` (~$111/mo) to `ci_micro` (~$10/mo) via Supabase Management API and verified live via `GET /billing/addons`.
- **Stage 7B ([#3358](https://github.com/u2giants/theoracle/issues/3358)) complete:** All 15 Oracle v4 AI seats were live-benchmarked (`$0.45` total), archived in `Dropbox/ai/bake-offs/theoracle/`, logged in [evals/bakeoffs/2026-12-31-oracle-v4-extract-3109-and-rerank.md](https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/2026-12-31-oracle-v4-extract-3109-and-rerank.md), [2026-12-31-oracle-v4-decision-first-seats.md](https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/2026-12-31-oracle-v4-decision-first-seats.md), [2026-12-31-oracle-v4-vision-and-embeddings.md](https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/2026-12-31-oracle-v4-vision-and-embeddings.md), and [2026-12-31-oracle-v4-verify-answer-grade-privacy.md](https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/2026-12-31-oracle-v4-verify-answer-grade-privacy.md) (PR [#3382](https://github.com/u2giants/theoracle/pull/3382)), seeded/assigned live in `u2giants/central_admin` ([PR #45](https://github.com/u2giants/central_admin/pull/45), [PR #46](https://github.com/u2giants/central_admin/pull/46), live `a55d4e5a`), and wired exclusively via POP Admin in PR [#3379](https://github.com/u2giants/theoracle/pull/3379).
- **Stage 8.2 live acceptance (`54/54 = 100.0%`):** Verified on live Ashburn Postgres (`p50 = 0.256s`, `p95 = 1.139s <= 8.0s`, `0` errors, `0` unauthorized disclosures, vs. legacy `0/54`) after PRs [#3385](https://github.com/u2giants/theoracle/pull/3385) and [#3388](https://github.com/u2giants/theoracle/pull/3388). Recorded in [docs/verification/2026-12-31-ops-greenfield-live-proof.md](https://github.com/u2giants/theoracle/blob/main/docs/verification/2026-12-31-ops-greenfield-live-proof.md); raw archive in `Dropbox/ai/bake-offs/theoracle/2026-12-31-stage82-live-acceptance-proof.zip` (SHA-256 prefix `7e490360881fda03`).
- **Stage 8.3 live cutover & decommission (PR [#3390](https://github.com/u2giants/theoracle/pull/3390), commit [`d05ebd96`](https://github.com/u2giants/theoracle/commit/d05ebd9620b516e574998d873baed93f3bec8a2a)):**
  - Deployed to Coolify (`oracle-api` + `oracle-worker` both healthy on `d05ebd96`) and Vercel (`https://oracle.designflow.app/version.json = d05ebd96`).
  - `oracle-falkordb` removed (`0` references in repo, container gone); `hetz` total RAM down to `9.3 GiB / 30 GiB`.
  - Pre-drop backups verified on `oracle-db-ash-1`: `repo1` Spaces `20270101-043951F_20270101-080852I`, `repo2` Synology `20270101-045428F_20270101-081552I`, WAL restore point `pre_stage83_cmap_drop` (`E/E2000700`).
  - Executed [apps/brain/ops/sql/decommission/010_drop_retired_cmap_graphrag.sql](https://github.com/u2giants/theoracle/blob/main/apps/brain/ops/sql/decommission/010_drop_retired_cmap_graphrag.sql) + `VACUUM ANALYZE`: Ashburn DB shrunk `35 GB -> 31 GB`, `0` retired `cmap` GraphRAG tables remain, post-drop smoke/privacy/MCP/web checks passed.
- **Live `ops` structured data counts (verified 2027-01-01 on Ashburn Postgres):**
  - `188,085` `ops.node` (14 POP kinds), `208,664` `ops.identifier`, `305,387` `ops.event`, `134,416` `ops.edge` (`86,183` `BLOCKS`, `43,966` `FULFILLS`, `4,267` `SUPPLIES`), `946` `ops.expectation_version`, `226` `ops.role_assignment`, `5,454` `ops.finding`.
- **Retained vs. bridged unstructured data counts (verified 2027-01-01 on Ashburn Postgres):**
  - Retained staging tables (100% intact): `171,449` `cmap.source`, `1,481,610` `cmap.chunk` (`1,279,308` already have 1024-dim vectors!), `229,613` `cmap.intake_item` (`111,806` email, `83,461` Teams chat, `34,346` ClickUp).
  - Currently inside `ops` evidence store: `1,938` `ops.evidence_item`, `539` `ops.evidence_span`, `485` `ops.sheet_row`, `0` `ops.observation`, `0` `ops.obligation_state`, `0` `ops.claim`, `0` `ops.job`.

### What is unfinished / deferred by `/wrap-up` scope freeze

1. **Post-drop live `oracle-worker` log errors (code bug — fix immediately in Step 1):**
   - [apps/brain/brain/__main__.py#L535](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/__main__.py#L535) still starts background thread `run_entity_vector_backfill` from [apps/brain/brain/entity_vector.py#L180-L207](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/entity_vector.py#L180-L207), which queries dropped table `cmap.entity_vector_backfill` (`UndefinedTable` in live `oracle-worker` logs).
   - [apps/brain/brain/consultant.py#L39-L56](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/consultant.py#L39-L56) still schedules daily legacy consultant jobs (`insights`, `patterns`, `gaps`, `unanswered`, `coverage`) that query retired/dropped `cmap` tables (flagged in [#3393](https://github.com/u2giants/theoracle/issues/3393)).
2. **Open AI review findings & automated fix PRs (check & land in Step 2):**
   - [#3392](https://github.com/u2giants/theoracle/issues/3392) (against PR `#3388`): real blocking bugs in [apps/brain/ops/answer/router.py#L113](https://github.com/u2giants/theoracle/blob/main/apps/brain/ops/answer/router.py#L113) (`"production approval"` matching inside `"pre-production approval"`) and [apps/brain/ops/answer/retrieve.py#L449-L452](https://github.com/u2giants/theoracle/blob/main/apps/brain/ops/answer/retrieve.py#L449-L452) (6-item cap dropping delayed Sales Orders and collapsing distinct ClickUp tasks with identical wording). Automated fixer already opened [PR #3394](https://github.com/u2giants/theoracle/pull/3394) — review, verify tests, and merge it!
   - [#3393](https://github.com/u2giants/theoracle/issues/3393) (against PR `#3390`): ran on earlier head `0869442e` (most findings were already fixed before merge in `d05ebd96`, EXCEPT `consultant.py:41-45` above and `chain.py:260` reporting frozen jobs as overdue). Audit and close once fixed.
   - Earlier advisory `review-finding` issues opened on Stage 2–8 PRs (`#3357`, `#3362`, `#3366`, `#3375`, `#3376`, `#3378`, `#3380`, `#3386`) remain open for triage/automated fixer follow-up.
3. **6-month unstructured history bridge + forward-only obligation enqueue (Step 3 — pending Albert's confirmation in §0):**
   - No one-time zero-LLM SQL copy has migrated retained `cmap.source`/`cmap.chunk` (with existing 1024-dim embeddings and visibility/access rules) and `cmap.intake_item` into `ops.evidence_item`/`ops.evidence_span`/`ops.evidence_access`/`ops.sheet_row`.
   - Live collectors bridge incoming messages to `ops.evidence_*`, but incoming messages do not yet enqueue forward-only `ops.job` rows for `ops/triage.py` -> `ops/extract_observations.py` -> `ops/fold_obligations.py`.
4. **1–2 working day live traffic watch on retired routes (Step 4):** Started `2027-01-01 5:26 AM EST` after `d05ebd96` deployed. Verify zero live user breakage on retired legacy routes, then close parent [#3324](https://github.com/u2giants/theoracle/issues/3324).
5. **Retired Supabase project deletion (Step 5):** Held on `ci_micro` per Q47 until Albert authorizes deletion on [#3326](https://github.com/u2giants/theoracle/issues/3326).

---

## 4. Everything we tried that did NOT work

1. **Calling OpenRouter chat completions on `cohere/rerank-4-fast` (`apps/brain/brain/main.py`):** First Stage 8.2 live acceptance scored `30/54` because `_live_ops_seat` routed the reranker seat through chat completions instead of OpenRouter `/api/v1/rerank`. **Fix (PR [#3385](https://github.com/u2giants/theoracle/pull/3385)):** Added native `/api/v1/rerank` client with ZDR and a `>= 0.25` relevance floor.
2. **Loose hybrid lexical/vector thresholds in `ops/answer/retrieve.py`:** `word_similarity >= 0.18` with uncapped cosine distance returned 12 noisy filler passages on abstention/margin traps. **Fix (PR [#3385](https://github.com/u2giants/theoracle/pull/3385)):** Tightened thresholds (`word_similarity >= 0.45`, `ts_rank_cd > 0.05`, cosine `<= 0.65`) and explicit `[]` abstention synthesis prompt.
3. **Letting `seat.synthesize` rewrite deterministic structured answers (`ops/answer/router.py`):** On blast-radius and stage-variance queries, sending clean structured rows through synthesis discarded `"deadline not known"` rows and added ~4s latency. **Fix (PR [#3388](https://github.com/u2giants/theoracle/pull/3388)):** Return deterministic structured answers directly (`p50` dropped `4.08s -> 0.256s`, `p95 = 1.139s`).
4. **Unbatched row-by-row `ops.spine.runner` (`O(N^2)` hang):** Initial live spine sync stalled on 305k events. **Fix (PR [#3383](https://github.com/u2giants/theoracle/pull/3383)):** Batched `sync_nodes`, `events_sync`, and `project_edges` to 1,000-row chunks; full live sync runs in `92.46s`.
5. **Changing `config.py` defaults to frozen/off for Stage 8.3:** Breaking existing unit tests that construct default `Settings()`. **Fix (PR [#3390](https://github.com/u2giants/theoracle/pull/3390)):** Keep production defaults (`BRAIN_LEGACY_GRAPHRAG_FROZEN=true`, `BRAIN_ANSWER_MAP_MODE=off`) in [compose.coolify.yaml](https://github.com/u2giants/theoracle/blob/main/compose.coolify.yaml) while leaving `config.py` test-safe.
6. **`pgbackrest backup` without `--start-fast`:** Hung waiting up to 15 minutes for a scheduled Postgres checkpoint. **Fix:** Run `CHECKPOINT;` on Ashburn Postgres immediately before or pass `--start-fast`.
7. **SSH to `oracle-db-ash-1` over Hetzner Private LAN port 22:** Intentionally firewalled (only Postgres `5432` is open on the private NIC). **Fix:** Always SSH to `oracle-db-ash-1` over Tailscale as user `ai`.
8. **Deleting `cmap.entity_vector_backfill` without removing `run_entity_vector_backfill` in `__main__.py`:** Discovered in post-drop `oracle-worker` logs (`UndefinedTable`). Deferred by `/wrap-up` scope freeze -> Step 1 below.

---

## 5. Root causes and key findings

1. **Why 6 months of unstructured history is intact yet invisible to `ops`:**
   - Stage 8.3 intentionally retained `cmap.source` (`171,449` rows), `cmap.chunk` (`1,481,610` rows, `1,279,308` embedded), and `cmap.intake_item` (`229,613` rows) in Ashburn Postgres and all blobs in DigitalOcean Spaces, dropping only the derived GraphRAG tables (`entity`, `mention`, `relation`, `community`, `claim`, `contradiction`, etc.).
   - Stage 3B ([PR #3373](https://github.com/u2giants/theoracle/pull/3373)) wired the collector-to-`ops` bridge for *newly arriving* messages and sheets, and Stage 5.3 ([PR #3384](https://github.com/u2giants/theoracle/pull/3384)) turned off historical LLM obligation extraction (Arm C won `44/44`). Nobody has yet run a one-time zero-LLM SQL copy from retained `cmap.source`/`cmap.chunk`/`cmap.intake_item` into `ops.evidence_item`/`ops.evidence_span`/`ops.evidence_access` (reusing existing 1024-dim embeddings so zero re-embedding spend is needed).
2. **Post-drop background threads in `oracle-worker`:**
   - [apps/brain/brain/__main__.py#L535](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/__main__.py#L535) spawns `run_entity_vector_backfill`, which calls [apps/brain/brain/entity_vector.py#L200-L207](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/entity_vector.py#L200-L207) against dropped `cmap.entity_vector_backfill`.
   - [apps/brain/brain/consultant.py#L39-L56](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/consultant.py#L39-L56) still schedules legacy `cmap` consultant sub-steps (`insights`, `patterns`, `gaps`, `unanswered`, `coverage`) that query dropped `cmap` tables.
3. **Router substring & blast-radius dedup bugs ([#3392](https://github.com/u2giants/theoracle/issues/3392)):**
   - [apps/brain/ops/answer/router.py#L113](https://github.com/u2giants/theoracle/blob/main/apps/brain/ops/answer/router.py#L113) matches `"production approval"` as a substring of `"pre-production approval"`.
   - [apps/brain/ops/answer/retrieve.py#L449-L452](https://github.com/u2giants/theoracle/blob/main/apps/brain/ops/answer/retrieve.py#L449-L452) truncates at 6 findings per hop and deduplicates by text wording instead of `(node_id, edge_id)` identity.

---

## 6. Exact next steps

1. **Fix post-drop `oracle-worker` background queries (no owner gate — start immediately):**
   - In a new worktree from `origin/main`, remove `run_entity_vector_backfill` startup in [apps/brain/brain/__main__.py#L38](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/__main__.py#L38) and [#L535](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/__main__.py#L535) (and guard [apps/brain/brain/entity_vector.py#L200-L207](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/entity_vector.py#L200-L207)), disable retired `cmap` sub-steps in [apps/brain/brain/consultant.py#L39-L56](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/consultant.py#L39-L56) when `BRAIN_LEGACY_GRAPHRAG_FROZEN=true`, and silence frozen-job overdue warnings in `chain.py:260` (closing [#3393](https://github.com/u2giants/theoracle/issues/3393)).
   - **You'll know it worked when:** CI passes, the PR merges and deploys to Coolify (`oracle-worker`), and 10 minutes of `oracle-worker` logs show zero `UndefinedTable` errors while `/health` and Graph/ClickUp collectors stay green.
2. **Verify and land [PR #3394](https://github.com/u2giants/theoracle/pull/3394) (`#3392`) and triage remaining open v4 `review-finding` issues (`#3357`, `#3362`, `#3366`, `#3375`, `#3376`, `#3378`, `#3380`, `#3386`):**
   - Inspect [PR #3394](https://github.com/u2giants/theoracle/pull/3394) against `#3392`, ensure regression tests cover `"pre-production approval"` vs `"production approval"`, `> 6` affected Sales Orders, and distinct ClickUp tasks with identical delay wording, merge via queue, and deploy.
   - **You'll know it worked when:** `#3392` is closed, `PR #3394` is merged and live on Coolify, and `ops.eval.live_acceptance` stays `54/54`.
3. **Once Albert confirms §0 item #1 — build and run the zero-AI-cost 6-month unstructured history bridge + forward-only obligation enqueue:**
   - Implement an idempotent, batched, fail-closed migration/bridge job in `apps/brain/ops/` that copies retained `cmap.source` + `cmap.chunk` (reusing existing 1024-dim vectors with `$0` embedding spend) and `cmap.intake_item` into `ops.evidence_item`, `ops.evidence_span`, `ops.evidence_access` (preserving `visibility_scope`, `allowed_employee_ids`, `mail_occurrence` copy counts, and `raw_visible=false` on email/Teams/private ClickUp!), and `ops.sheet_row` for retained spreadsheets.
   - Wire newly ingested messages in the Stage 3B intake bridge ([apps/brain/ops/intake_adapter.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/ops/intake_adapter.py)) to enqueue forward-only `ops.job` work for `triage` -> `extract_observations` -> `fold_obligations` (strictly forward-only; never retroactively LLM-reading old emails).
   - **You'll know it worked when:** Ashburn Postgres shows all eligible retained sources/chunks/messages represented in `ops.evidence_item` / `ops.evidence_span` with existing vectors intact, `test_ops_privacy_fail_closed.py` and live privacy checks pass with `0` unauthorized disclosures, a real live question about a historical uploaded document / meeting transcript returns grounded `said` citations from `ops`, and newly arriving messages produce live `ops.observation` / `ops.obligation_state` rows with zero unexpected AI spend spike.
4. **Complete the 1–2 working day retired-route traffic watch (started 2027-01-01 5:26 AM EST) and close [#3324](https://github.com/u2giants/theoracle/issues/3324):**
   - Check Coolify/Vercel logs on 2027-01-02 or 2027-01-03 EST for any caller still hitting retired legacy routes or errors. Once clean (and Steps 1–3 above verified), update [plan_oracle_greenfield_operational_brain.md](https://github.com/u2giants/theoracle/blob/main/plan_oracle_greenfield_operational_brain.md) `STATUS`, retire this `HANDOFF.d/` file under `AGENTS.md` §3a, and close [#3324](https://github.com/u2giants/theoracle/issues/3324).
   - **You'll know it worked when:** `#3324` is closed with live proof and this handoff file is deleted in the closing PR.
5. **Only when Albert explicitly authorizes deletion — permanently delete the retired Oracle Supabase project and close [#3326](https://github.com/u2giants/theoracle/issues/3326):**
   - **You'll know it worked when:** Albert's explicit deletion OK is recorded on `#3326`, the Supabase project is deleted, and `#3326` is closed.

---

## 7. Constraints and gotchas in force

- **Public repository (`u2giants/theoracle`):** Never write employee names, emails, private IDs, raw quotes, concrete IPs, or secrets into commits, PRs, issues, or docs. Pass `ai-doc-safety --changed origin/main` before merging.
- **Worktree isolation & landing-only canonical checkout:** Always create a fresh git worktree from `origin/main` before editing; run `ai-task-gates start --class <class>`. Never push directly to `main`; merge via `ai-gh pr merge <pr> --merge --auto` + `ai-pr-wait <pr>`.
- **Host vs. app boundary:** <https://github.com/u2giants/ansible> owns `hetz` and `oracle-db-ash-1` host/OS/firewall/backups; Coolify owns `oracle-api` and `oracle-worker`.
- **Fail-closed privacy:** Any historical bridge into `ops.evidence_*` MUST populate `ops.evidence_access` atomically and enforce `raw_visible = false` for all email, Teams chat/files, and private ClickUp spaces (`MailPrivacyMiddleware`). Never expose raw message text or quote excerpts from private channels.
- **POP standard terms:** Always use exact terms from [standard-terms.md](https://github.com/popcre/shared-db/blob/main/docs/business-rules/standard-terms.md) (`concept approval`, `PPS approval`, `pre-production approval`, `production approval`, `buyer approval`, `Sales order`, `Production PO`, `Sample`, `Licensor`).
- **Model selection:** All 15 AI seats resolve dynamically from POP Admin (`u2giants/central_admin`); never hardcode model IDs or bypass ZDR.
- **Delegation:** Albert requested delegating implementation work in this program to Codex `gpt-6.2-sol` `medium` helpers in isolated worktrees while keeping schema contracts, privacy verification, PR merges, and live proof under coordinator verification.

---

## 8. Access and environment

- **Production web:** <https://oracle.designflow.app> (Vercel auto-deploys `main`; verify `/version.json`).
- **Production brain:** Coolify on `hetz` (`oracle-api` and `oracle-worker`, built from `ghcr.io/u2giants/theoracle-brain`).
- **Production database:** Dedicated 16 GB Hetzner Cloud Ashburn Postgres 18.7 (`oracle-db-ash-1`, accessed from `hetz` over Hetzner Private Network, and for admin ops via Tailscale SSH as user `ai`). Backups via `pgBackRest` (`repo1` DigitalOcean Spaces, `repo2` Synology SFTP).
- **Credentials location:** 1Password vault `vibe_coding` (credentials only — never store files or handoffs in 1Password). Key items include Ashburn Postgres (`oracle-db-ash-1`) credentials, DigitalOcean Spaces keys, Coolify API token, Vercel token, Supabase Management API token (for retired project management on `#3326`), and Microsoft Entra OIDC app credentials.
- **Bake-off & live-proof raw archives:** `Dropbox/ai/bake-offs/theoracle/` (keep raw outputs and private eval samples out of GitHub).

---

## 9. Open questions and risks

- **Risk — Historical bridge privacy regression:** Copying `171k` `cmap.source` and `230k` `cmap.intake_item` rows into `ops.evidence_*` without faithfully translating every `visibility_scope`, `allowed_employee_ids`, `mail_occurrence` revocation link, and `raw_visible = false` flag could expose private content. **Mitigation:** Require unit + disposable-Postgres integration tests (`test_ops_privacy_fail_closed.py` + last-copy revocation test on bridged rows) before running against Ashburn Postgres.
- **Risk — Vector dimension / index size during bulk copy:** `1,279,308` existing 1024-dim vectors are already computed in `cmap.chunk`; copying them in batches (e.g., 5,000–10,000 rows per transaction) avoids WAL bloat and keeps `oracle-db-ash-1` disk and `pgBackRest` incremental backups bounded. Check disk headroom on `oracle-db-ash-1` before starting.
- **Risk — Unattended background errors in `oracle-worker`:** Until Step 1 lands, `entity_vector.py` logs repeated `UndefinedTable` exceptions on every poll cycle and daily `consultant_refresh` will fail on retired `cmap` sub-steps. Fix Step 1 first.
- **Dated decisions preserved here (and in owning docs):**
  - `2027-01-01`: Q47 — retired Oracle Supabase project downgraded to `ci_micro` and kept intact until Albert authorizes deletion ([#3326 comment](https://github.com/u2giants/theoracle/issues/3326#issuecomment-8280995853)).
  - `2027-01-01`: Stage 8.3 live cutover, FalkorDB removal, and retired `cmap` GraphRAG table drop executed on `d05ebd96` with verified `pgBackRest` backups and WAL restore point `pre_stage83_cmap_drop`.
  - `2026-12-31`: Stage 5.3 locked Arm C + forward-only obligation tracking (no historical LLM email reread) in [2026-12-31-ops-four-arm-trial.md](https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/2026-12-31-ops-four-arm-trial.md).

---

## Completeness Gate Audit (`session-docs-update` & `handoff-writer`)

1. **Comprehensive enough for a brand-new developer with zero project or session context?** **Yes.** §1 defines the app, repos, stack, Ashburn Postgres, DigitalOcean Spaces, Entra SSO, and POP Admin; §2–§3 state the exact mission, deployed SHA (`d05ebd96`), closed/open issues, exact live row counts (`ops` vs. retained `cmap`), and every deferred item with GitHub URLs.
2. **Detailed enough to continue as effectively as this session right now?** **Yes.** §0 consolidates the one blocking business question (with recommendation, choices, and what it blocks) plus all settled rulings; §4 records all 8 dead ends and production fixes; §5 explains the exact root causes of the retained-history gap, `oracle-worker` errors, and `#3392` findings with GitHub URL line references.
3. **Every relevant detail for flawless execution included (background, goals, current state, failures, decisions, constraints, risks, exact next actions, verification gates)?** **Yes.** §6 gives 5 ordered steps with explicit `"You'll know it worked when"` gates; §7–§9 capture every public-repo, privacy, worktree, standard-term, credential-location, and vector/disk risk; zero machine-local paths or sensitive values appear anywhere.
