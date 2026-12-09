---
issue: 768
status: OPEN
owner: antigravity/clickup-content-followup-768
summary: "Follow-up handoff for remaining ClickUp workspace file sweep, Q4 handoff ranking, history writeback, and pre-v2 field re-ingest."
kind: handoff
read-when: resuming ClickUp content recovery follow-ups for Oracle issue 768
---

# ClickUp Content Recovery & Employee Answers — Follow-Up Handoff (#768)

## 0. Business decisions only the owner can make

None — nothing in this workstream needs the owner. All technical approvals, deployments, CI waits, and live verification checks belong to the AI session.

### Already settled — do NOT re-ask (owner rulings)
- **2026-12-08 (scope & quality):** Preserve originals, anchors, ClickUp permissions (`workspace` / `restricted` / `quarantined`), exact verbatim evidence, and explicit uncertainty. Never lower quality for cost unless a blind test proves equal or better output.
- **2026-12-08 (safety & truthfulness):** Zero writes back to ClickUp, zero access widening, zero manufactured history completeness, and zero real ClickUp titles, people, emails, URLs, or passage excerpts committed to Git or GitHub comments (publish aggregate counts, SHAs, and synthetic fixtures only).

---

## 1. What this application is

The Oracle is the Company Map for POP Creations / Spruce Line. It ingests ClickUp tasks/Docs/attachments, Teams chats, emails, and company documents into a searchable knowledge graph and answers employee questions with verbatim cited quotes enforced by per-caller permissions.

- **Repository:** https://github.com/u2giants/theoracle
- **Plan file:** [plan_clickup_content_recovery.md](https://github.com/u2giants/theoracle/blob/main/plan_clickup_content_recovery.md)
- **Tracking issue:** https://github.com/u2giants/theoracle/issues/768
- **Architecture:** Next.js web app on Vercel ([apps/web](https://github.com/u2giants/theoracle/tree/main/apps/web)), Python brain service on Coolify (`https://oracle-brain.designflow.app`, Coolify app ID `uge6pfm4qapktivto4981mtg`, [apps/brain](https://github.com/u2giants/theoracle/tree/main/apps/brain)), and Supabase Postgres (`cmap` schema) + FalkorDB.

---

## 2. What we set out to do this session, and why

We picked up [plan_clickup_content_recovery.md](https://github.com/u2giants/theoracle/blob/main/plan_clickup_content_recovery.md) from predecessor handoff `HANDOFF.d/2026-12-08T1915Z-edge-dev4-codex-clickup-content.md` (retired in PR #1123) to deliver end-to-end ClickUp Docs, attachment (all 5 surfaces), typed custom-field, and provable history recovery with live non-admin `/answer` citation proof on `#768`.

Prior to our work, ClickUp collector tasks only stored basic task headers and comments; ClickUp Docs and attachments never entered ingestion, populated custom fields were omitted from searchable passages, and non-admin answer citations for Docs/attachments/fields had not been proven live.

---

## 3. Current state — what is true right now

### Completed, merged on `main`, and verified live
- **PRs merged to `main` from this workstream:**
  - PR `#1089` ([31b738fd](https://github.com/u2giants/theoracle/commit/31b738fdb871913cd7bf8532a2d902b5e5c6b331)): Phases A–C + Step 10 core (`clickup_inventory.py`, `clickup_docs.py`, `clickup_files.py`, `clickup_fields.py`, `clickup_history_recovery.py`, `visibility.py`, `065_clickup_content_recovery.sql`, serving-route ACLs, Steps 1–9 live/pilot proof).
  - PR `#1096` ([93f046e5](https://github.com/u2giants/theoracle/commit/93f046e57f96fd41c8b218e7ec779e12be0cabeb)): `x-upsert: true` storage uploads, module-safe `get_storage`, `fetch_task_detail=True`, targeted `task_ids`, field-refresh ingest enqueue.
  - PR `#1098` ([ea42f008](https://github.com/u2giants/theoracle/commit/ea42f0086223aed621fa2430e9aefb555e23bede)): ASCII `_safe_storage_name`, ready-status downgrade guard, direct `GET /task/{id}` for missing tasks.
  - PR `#1102` ([9e0c4380](https://github.com/u2giants/theoracle/commit/9e0c4380464deef528e5db17d4a5c40d4f4685db)): Route `read_source` -> `MAIN_LANE` and targeted content recovery -> `INTAKE_LANE`.
  - PR `#1106` ([90ff5c8e](https://github.com/u2giants/theoracle/commit/90ff5c8ed37ac67737e5c8b9ed0e370da402cdfd)): 45 MB storage cap, compact `.extracted.md` via `pypdfium2` for oversized PDFs, clean per-item skip (`storage_size_limit_exceeded`) for oversized binaries.
  - PR `#1110` ([31e3d547](https://github.com/u2giants/theoracle/commit/31e3d5473dfdab957d5cd1c30e6fcd399d17507a)): General reader workers prioritize `read_source` ahead of older `classify_extract` backlogs.
  - PR `#1116` ([1726c778](https://github.com/u2giants/theoracle/commit/1726c77825453f164effc32071ce6ce59dfeae93)): Per-source `assign_sources_functions` inside `read_source` + `assign_functions` backfill + targeted field-refresh versioning.
  - PR `#1118` ([ef7f63ee](https://github.com/u2giants/theoracle/commit/ef7f63ee99152a6efdde47eb6b203dfdf9a37855)): Quote tier cap inside evidence reserve (`QUOTE_RESERVE_SHARE = 0.25`).
  - PR `#1120` ([65c1b0f7](https://github.com/u2giants/theoracle/commit/65c1b0f7198df17ea677b0dfbcd31285d7573816)): Active-tx HNSW `iterative_scan` (`ef_search = 100`), tempered RRF recency, and per-source diversity (`MAX_CHUNKS_PER_SOURCE_PRIMARY = 3`).
  - PR `#1122` ([ba9430f9](https://github.com/u2giants/theoracle/commit/ba9430f936085a25dee534e814f468e0dda94e39)): `[chunk_id: <id>]` prefix on `PASSAGES` and verbatim passage citation instructions.
  - PR `#1123` ([77e3ca02](https://github.com/u2giants/theoracle/commit/77e3ca025fada10a707aa21b870dc39569e9e65c)): Plan STATUS closeout + predecessor handoff retirement.
  - Note: Independent sessions have since landed additional commits on `main` through `0a5b77f2ed69` (including PR `#1128` / [9c5c2fa4](https://github.com/u2giants/theoracle/commit/9c5c2fa4) quote interleaving, `#1129`, `#1133`, `#1135`). Confirm the latest Coolify `BRAIN_IMAGE_TAG` before benchmarking.
- **Live Coolify production state (verified Dec 9, 2026):**
  - Deployed commit `ba9430f936085a25dee534e814f468e0dda94e39` with `/health` HTTP 200 `{"ok": true, "db": true, "graph": true}`.
  - ClickUp connector `status = 'healthy'`, resumable `clickup_content_files_cursor = "1ec7m37"` (`13,160` active ClickUp header tasks total; `13,122` remaining past cursor).
  - Synced counts: `41` Docs (`21` quarantined, `18` restricted, `2` workspace), `60` pages (`30` ready, `30` blank skipped), `31` ready workspace attachments (`37` skipped/quarantined), `71` active `cmap.source_parent_link` rows, `0` duplicate active versions, `0` orphans, `0` unassigned ready ClickUp content chunks (`129/129` `doc_page` chunks, `24/24` `attachment` chunks), and `200,205` `cmap.clickup_task_event` rows.
  - Step 11 sequential non-admin verification (`11/11` HTTP 200, `100%` cited chunks HTTP 200, `0` restricted/quarantined leaks): `Q1_doc_page` (`7` cits, `2/3` expected values, `0.60` support, target cited and excluded on unauthorized probe), `Q2_attachment_only` (`2` cits, 180 MB PDF `.extracted.md` cited, `2/2`, `0.67`), `Q3_custom_fields` (`3` cits, versioned task cited, `2/2`, `0.75`), `Q8`/`Q9` controls HTTP 200 (`15` & `12` cits). Signed aggregate receipt posted at https://github.com/u2giants/theoracle/issues/768#issuecomment-7536117654.

### Open follow-up tracks (what remains)
1. **Track A — Full-workspace ClickUp attachment sweep:** `13,122` active ClickUp header tasks remain past `clickup_content_files_cursor = "1ec7m37"`. No `clickup_content` sweep job is currently queued/running.
2. **Track B — `Q4` cross-source handoff answer ranking:** Target restricted Doc page (`8c3548c7-6b8f-487d-a74d-5362dde4886d`) entered `candidates_retrieved` for the authorized caller (`0` leaks on unauthorized probe) but dropped out of `items_kept_in_budget`. Its highest-cosine chunks (`0.7664`, ordinals 0–3) were tagged `production-quality` / `logistics-shipping` / `compliance-testing`, while `Q4` routed to `it-systems` / `sales-customer-accounts` / `sourcing-vendor-management` (only ordinal 4 carried `it-systems: 0.205`). Also test whether newer `main` commit `#1128` (`9c5c2fa4`) affects `Q4`/`Q5`/`Q7` citations once deployed.
3. **Track C — Remaining ClickUp history writeback & pre-v2 custom-field thread re-ingestion:**
   - Step 8 read-only cohort audit verified `873` incomplete tasks (`312` with `1,506` new `bulk_time_in_status` transitions, `0` newly complete), leaving production writeback of those `1,506` bounded transitions and `Q5` re-check unexecuted live.
   - `include_fields_refresh` rewrote `body_text` on `cmap.intake_item` for custom-field tasks, and PR `#1116` versioned `Q3` (`1gamtxbgv1r`) explicitly via `task_ids`, whereas `BRAIN_INTAKE_ENABLED=false` on Coolify kept older non-`Q3` custom-field `cmap.intake_thread` rows pointing at pre-v2 sources.

---

## 4. Everything we tried that did NOT work (dead ends)

1. **Supabase Storage repeat upload without upsert:** Failed with HTTP `400` on existing keys -> Fixed in `#1096` with `"x-upsert": "true"` and hash-match skip.
2. **Import-time `from brain.storage import get_storage`:** Broke monkeypatch test isolation -> Fixed in `#1096` via `from brain import storage as storage_mod`.
3. **Relying on list-API task payloads for attachments:** Stored empty `attachments: []` on `0/13,241` tasks -> Fixed in `#1096` via `fetch_task_detail=True`.
4. **Raw macOS `\u202f` filenames & secondary skipped links:** Triggered Storage `InvalidKey` and downgraded `ready` items -> Fixed in `#1098` via `_safe_storage_name` and `WHERE NOT` status guard.
5. **Running ClickUp content/reads on `intake_backfill`:** Blocked behind multi-hour `clickup_paths` and OpenAI batch `relations` jobs -> Fixed in `#1102` + `#1110` (`MAIN_LANE` for `read_source` + `READER_KINDS` prioritization).
6. **Uploading > 50 MB raw binaries to Supabase Storage:** Hit HTTP `413` behind Cloudflare 100 MB / Supabase 50 MB limit -> Fixed in `#1106` (`MAX_RAW_STORAGE_BYTES = 45 MB`, compact `.extracted.md` for PDFs, clean per-item skip for huge `.psd`/binaries).
7. **Relying on global `function_assign` backlog:** Global `function_assign` job queued >20 hours across `51,300` chunks while `answer.py` hard-filters every retrieval arm on `cmap.chunk_function` -> Fixed in `#1116` with per-source `assign_sources_functions`.
8. **`with conn.transaction(): conn.execute("SET LOCAL hnsw.iterative_scan ...")`:** Committed immediately on block exit, resetting `SET LOCAL` back to `off` before `_select_chunks` ran -> Fixed in `#1120` by dropping the nested commit block.
9. **Unbounded `quotes` tier + full `recency_multiplier` inside RRF:** One 1,072-quote authoritative source (`b8e077bd`) filled 8–10 passage slots and buried Rank #1 older SOPs/PDFs -> Fixed in `#1118` (`QUOTE_RESERVE_SHARE = 0.25`) + `#1120` (gentle recency + 3-chunk-per-source cap).
10. **Hiding `chunk_id` on `PASSAGES`:** Forced the model to guess IDs or omit citations when pre-extracted `QUOTES` didn't fit -> Fixed in `#1122` by adding `[chunk_id: <id>]` to `_passage_text`.
11. **Concurrent `/answer` load (`max_workers=2`):** Caused container memory/CPU spikes (`502`/`503`) -> Always run Step 11 sequentially (`max_workers=1`).
12. **Blocked/quirky local tools:** Never run `ai-gh run watch` (forbidden by wrapper; use `ai-gh run list`/`view` + timers); on Windows Git Bash, `TZ=America/New_York date` falls back to GMT (compute Eastern time via OS timezone APIs).

---

## 5. Root causes and key findings

- **Function routing vs retrieval:** Every routed `/answer` call filters by `EXISTS (SELECT 1 FROM cmap.chunk_function ...)`. Any newly read source without `chunk_function` is invisible until [assign_sources_functions](https://github.com/u2giants/theoracle/blob/0a5b77f2ed69/apps/brain/brain/function_assign.py#L692) runs (now automatic inside `handle_read_source`).
- **Filtered HNSW & ranking:** Filtered pgvector top-k queries collapse without active-transaction `hnsw.iterative_scan = relaxed_order` and `hnsw.ef_search = 100` ([_configure_hnsw_scan](https://github.com/u2giants/theoracle/blob/0a5b77f2ed69/apps/brain/brain/answer/answer.py#L1298)), gentle recency in [_fuse](https://github.com/u2giants/theoracle/blob/0a5b77f2ed69/apps/brain/brain/answer/answer.py#L1458), and per-source diversification.
- **Verbatim passage citations:** [_passage_text](https://github.com/u2giants/theoracle/blob/0a5b77f2ed69/apps/brain/brain/answer/answer.py#L1727) + [answer_local.md](https://github.com/u2giants/theoracle/blob/0a5b77f2ed69/apps/brain/brain/prompts/answer_local.md#L43-L45) now expose `[chunk_id: ...]` while `_finalize_citations` still strictly validates exact substring match against `chunk["text"]` and `prompt_text`.
- **Attachment sweep & fields:** [run_clickup_content](https://github.com/u2giants/theoracle/blob/0a5b77f2ed69/apps/brain/brain/intake/collect.py#L564) checkpoints per-task via `clickup_content_files_cursor`; [MAX_RAW_STORAGE_BYTES](https://github.com/u2giants/theoracle/blob/0a5b77f2ed69/apps/brain/brain/intake/clickup_files.py#L53) keeps uploads under Supabase limits; [queue_clickup_content_recovery](https://github.com/u2giants/theoracle/blob/0a5b77f2ed69/apps/brain/brain/api/intake.py#L478) exposes bounded parameters (`max_tasks`, `max_attachments`, `task_ids`, `assign_functions`).
- **History recovery:** [audit_incomplete_cohort_readonly](https://github.com/u2giants/theoracle/blob/0a5b77f2ed69/apps/brain/brain/intake/clickup_history_recovery.py#L173) and [merge_task_history](https://github.com/u2giants/theoracle/blob/0a5b77f2ed69/apps/brain/brain/intake/clickup_history_recovery.py#L90) preserve uncertainty explicitly without inventing creation boundaries.

---

## 6. Exact next steps

### Track A — Resume full-workspace ClickUp attachment sweep
1. Inspect `GET https://oracle-brain.designflow.app/intake/clickup/content-status` and prod read-only `cmap.job` (`intake_backfill` lane) to ensure no conflicting sweep is active.
2. Trigger bounded resumable batches via `POST https://oracle-brain.designflow.app/intake/clickup/content-recovery` with `{"include_docs": false, "include_files": true, "include_fields_refresh": false, "max_tasks": 500}` (adjust `max_tasks` after measuring throughput/rate limits).
3. Monitor `clickup_content_files_cursor` advancing past `1ec7m37` and monitor `cmap.clickup_content_item` (`ready` / `skipped` / `quarantined` reasons), zero duplicate active sources, and zero `intake_backfill` starvation.
4. **You'll know it worked when** the full sweep finishes cleanly (`clickup_content_files_cursor` cleared in `cmap.connector_state`), every ready attachment has `cmap.chunk_function` populated, and every skipped/quarantined item carries an explicit reason with `0` duplicate active sources or orphan parent links.

### Track B — Tune `Q4` cross-source handoff ranking & verify on live `/answer`
1. Check current Coolify `BRAIN_IMAGE_TAG` vs latest `main` (`0a5b77f2ed69`, including `#1128` quote interleaving); deploy latest green `main` SHA if ahead, then test `Q4` live (`POST /answer`, sequential `max_workers=1`) as the authorized non-admin caller plus unauthorized probe.
2. If `8c3548c7-6b8f-487d-a74d-5362dde4886d` still drops from `items_kept_in_budget`, inspect in a fresh `cmap.answer_trace` whether the blocker is (a) function-routing mismatch across ordinal 0–3 (`production-quality`/`logistics-shipping`) vs `Q4`'s routed functions, (b) `it-systems` weight (`0.205` just above `0.2`) ranking ordinal 4 below top-16 HNSW/RRF, or (c) Passage budget eviction.
3. Implement and test a clean, principled improvement (e.g., routing/source-level function propagation or passage diversification in `_local_answer` / `answer.py`) without widening ACLs, merge via PR, deploy, and re-run the sequential non-admin Step 11 suite.
4. **You'll know it worked when** authorized `Q4` retrieves and keeps `8c3548c7-6b8f-487d-a74d-5362dde4886d` in `items_kept_in_budget` and cites its expected facts, unauthorized `Q4` probe has `0` leaks, and `Q1`–`Q3` + `Q8`/`Q9` controls stay green.

### Track C — Complete bounded history writeback & pre-v2 custom-field thread re-ingestion
1. Confirm exact production write path (via `clickup_history_recovery.merge_task_history` inside an approved brain job/endpoint — never manual SQL writes on prod) to persist the `312` incomplete-task / `1,506` `bulk_time_in_status` transitions while preserving explicit uncertainty flags (`no_complete_boundary`), then re-verify `Q5` live.
2. Query read-only `cmap.intake_item` + `cmap.intake_thread` counts for ClickUp tasks whose header `body_text` changed to `v2` custom fields (`fields_refreshed`) yet whose `cmap.intake_thread.source_id` predates the field refresh; batch-reingest those threads (preserving `visibility_scope` / `allowed_employee_ids`) via `run_clickup_content(..., include_fields_refresh=True, task_ids=[...])` or a bounded job so `BRAIN_INTAKE_ENABLED=false` stays respected.
3. **You'll know it worked when** all provable `bulk_time_in_status` events are persisted idempotently with zero fabricated completion boundaries, all non-retracted custom-field ClickUp threads reflect `v2` fields in live `cmap.source` chunks, and every remaining `- [ ] live proof` item on `#768` can be checked off with aggregate receipts.

---

## 7. Constraints and gotchas in force

- **Task gates:** Run `ai-task-gates start --class <code>` (or `deployment`) before editing/deploying (`HANDOFF.d/` edits also trigger `code` class escalation on `ai-pr-wait`).
- **Database safety:** Prod DB access is strictly read-only (`options='-c default_transaction_read_only=on'`); structural DB changes in `cmap` use brain migrations (and shared schema changes go through `popcre/shared-db`). Never touch `brain_test` on local port `55432` (belongs to another worktree); create your own DB name if running local pytest.
- **Git & PR rules:** Use isolated worktrees, verify `git var GIT_COMMITTER_IDENT`, sign PRs/issue comments with your session signature + Eastern time, queue merges via `ai-gh pr merge <n> --merge --auto` (never `--admin`/`--squash`), wait with `ai-pr-wait <n>`, and never push directly to `main`.
- **Privacy:** Never put real ClickUp titles, people, emails, tokens, URLs, or passage excerpts into Git, PRs, GitHub comments, or chat.

---

## 8. Access and environment

- **1Password vault:** `vibe_coding` (read via `op` inside protected process only — never echo secrets):
  - ClickUp API token: item `vd5q2ryp7rm3fytxl65pkx5ysu` (`api token`)
  - Prod Supabase session pooler: item `qcuyabwseaptvuzvtjejffi2ou` (`oracle_session_pooler`)
  - Brain shared API token: item `4lm6bpl7bc25lqne4meumwcd2a` (`BRAIN_SHARED_TOKEN`)
  - Coolify API token: item `u3aqw63jqnkmnziip3gp5hwb5m` (credential/token field)
- **Services:** Coolify `oracle-brain` (`uge6pfm4qapktivto4981mtg`, `https://oracle-brain.designflow.app`), GitHub `u2giants/theoracle`.
- **Private benchmark artifacts:** Kept strictly out-of-repo in local temp storage (`clickup-recovery-768`) on `edge-dev`; on another machine, regenerate private inventory/questions locally via `brain/intake/clickup_inventory.py` without committing them.

---

## 9. Open questions and risks

- **ClickUp API rate limits (`429`) during 13,122-task sweep:** Keep `max_tasks` bounded (`300–500` per batch) so retries/checkpoints advance cleanly without blocking `intake_backfill`.
- **Large binary attachments (> 45 MB):** Non-PDF binaries exceeding `MAX_RAW_STORAGE_BYTES` are skipped cleanly by design (`storage_size_limit_exceeded`); report counts in aggregate reconciliation rather than raising limits into Cloudflare/Supabase `413` errors.
- **Custom-field thread re-ingestion spend:** Re-ingesting custom-field threads with `ingest_tier = 'full'` triggers classification/extraction; keep batch sizes bounded and obey `BRAIN_INTAKE_MAX_USD`.

---

## Handoff completeness audit (`session-docs-update` gate)

1. **Comprehensive enough for a stranger with zero chat context to pick up without asking a question?** **Yes** — §§0–3 capture owner rulings, live deployed SHA, exact DB cursor/counts, Step 11 scorecard, and all three open tracks with entry points.
2. **Detailed enough to continue as effectively as this session with every non-obvious discovery included?** **Yes** — §4 captures all 12 resolved dead ends (Storage upsert/413/filename sanitization, HNSW `SET LOCAL` commit bug, RRF recency + quote-reserve starvation, `[chunk_id: ...]` omission, worker starvation, sequential benchmark requirement) and §5 links exact GitHub lines.
3. **Every detail needed for flawless execution included (background, goals, current state, failures, decisions, constraints, risks, next actions, verification gates, GitHub-only URLs, 1Password locations)?** **Yes** — all 10 sections (`0–9`), concrete Track A/B/C verification gates (`"You'll know it worked when ..."`), secret locations (`vibe_coding` IDs only), and GitHub-only URLs checked.
