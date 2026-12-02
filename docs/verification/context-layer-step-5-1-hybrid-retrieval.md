---
summary: "Steps 5.1 and 5.2 proof: hybrid word + meaning search, neighbouring-message expansion, capped operational-record lookup, migration 050 lock timing, tests, deploy and production checks (counts only)."
kind: proof
status: done
read-when: continuing plan_context_layer_and_messy_stream_brain.md Steps 5.2, 5.3, 5.4, 7.1 or 8.2, or checking how answer retrieval ranks passages
---

# Steps 5.1 and 5.2 — hybrid retrieval and answer trace: verification

Issue #768, plan `plan_context_layer_and_messy_stream_brain.md` Step 5.1. Counts only; no names or source text.

## What changed

- `apps/brain/brain/sql/050_hybrid_lexical_and_trace.sql`: `cmap.chunk.fts_en`, `cmap.chunk.fts_simple`, `cmap.entity.fts_simple` (stored generated `tsvector`, GIN indexes) and `cmap.answer_trace` (with `source_ids uuid[]` so `brain/intake/retract.py` can delete traces of a retracted source).
- `apps/brain/brain/answer/lexical.py`: OR query of the question's non-stopword words for `fts_en`; code tokens (anything with a digit) and CJK bigrams for `fts_simple`; RRF with k = 60.
- `apps/brain/brain/answer/answer.py`: `_select_chunks` and `_select_entities` add the lexical arm under the same function scope (weight ≥ 0.2), supersession and retraction filters; `_fuse` ranks by `rrf × source_weight × Step 3.2 authority-rule boost`, with `rag_only` records always after process sources; `_expand_parent_threads` (ordinal ±1, at most 25% of the 35% evidence reserve, placed after direct hits); `_is_operational_lookup` + `_select_operational` (at most 5 `rag_only` records, tagged `[OPERATIONAL RECORD — NOT PROCESS RULE]`).

## Migration lock timing

Plan limit: 60 s. Timed on a synthetic copy at production size (22,246 chunks, avg 968 characters, 304 MB; 66,455 entities; production measured read-only 2026-12-02 12:15 AM EST at 22,246 chunks / 380 MB / 66,455 entities): `fts_en` 3.7 s + index 1.9 s, `fts_simple` 4.6 s + index 1.0 s, entity `fts_simple` 4.0 s + index 0.2 s. **Total ≈ 15.4 s**, so the stored-column design stays (no batched backfill needed).

## Tests (gate)

`apps/brain/tests/test_hybrid_retrieval.py`: `test_exact_sku_code_found_by_lexical_when_cosine_low`, `test_rrf_respects_function_scope_and_supersession`, `test_parent_thread_expansion_preserves_adjacent_caveat`, `test_rag_only_tagged_and_never_overrides_authoritative_policy`, `test_cjk_simple_fts_matches_entity_and_chunk`, `test_long_question_still_gets_lexical_hits`, `test_code_token_matched_on_simple_config_inside_long_question`; plus `tests/test_answer.py`, `tests/test_answer_language.py`, `tests/test_scoring.py`, `tests/test_schema.py`, `tests/test_authority_rules.py`. Synthetic fixtures only.

## Step 5.2 — answer retrieval trace (PR #831)

- `answer_question()` returns `trace_id` and `strategies_fired` and writes one `cmap.answer_trace` row in the background (ids, titles, counts; question as sha256 only; a failed write never fails the answer).
- Admin-only `GET /answer/traces` and `GET /answer/traces/{id}`; `/map/ask` shows admins a collapsed "Retrieval trace" drawer.
- Tests: `test_hybrid_retrieval.py::test_answer_trace_records_kept_and_dropped_items`, `::test_trace_write_failure_never_fails_answer`, `test_api_auth.py::test_answer_trace_routes_are_admin_only`, Playwright `admin sees the collapsed retrieval trace drawer under an answer` — screenshot [`30-retrieval-trace.png`](../../apps/web/tests/__screenshots__/map/30-retrieval-trace.png) (synthetic trace; checked visually); `pnpm lint`, `pnpm typecheck` green.

## Shipped

- Step 5.1: PR #807, merge `416e554990e1d1bcca6e1d17186e5c1d92e8d2a5`, Brain CI run `46827837771` (green). Full local suite 994 passed.
- Step 5.2: PR #831, merge `6d8457461c11558c21b6b812d0ab50a9ca9be55e`, Brain CI run `46831090361` (green).
- Released as brain image `5c175af670738d518c5ce67e2df94d03f80d1156` (also carries Steps 3.4 and 8.3's `051` indexes): Coolify `oracle-brain` deployment `5yu39e3lqupbblt7qw2udv6u`. Drained 3:17 AM EST (0 running jobs), live and undrained 3:20 AM EST.

## Production (read-only checks, 2026-12-02 3:20 AM EST)

- `/health` → `{"ok":true,"db":true,"graph":true}`.
- Migration `050` applied: 3 of 3 new search columns, 4 of 4 new indexes (`chunk_fts_en_idx`, `chunk_fts_simple_idx`, `entity_fts_simple_idx`, `answer_trace_source_ids_idx`), `cmap.answer_trace` exists.
- Word search works on real data: 28,859 of 28,859 chunks have `fts_en`; an OR query `licensor | approval` matches 12,622 chunks; a Chinese prefix query on `fts_simple` matches 2.
- `GET /answer/traces` (admin) → `200`, empty list; without admin → `401`/`403`. `GET /relations/quality` (Step 3.4, admin) → `200`.

## Pending live proof (blocked by #801)

A live `POST /answer` returned `502` ("frontier answer failed after retries"): the question embedding and model calls fail on the OpenRouter guardrail tracked in #801. So these are **pending on #801**: the first real `cmap.answer_trace` row, the drawer on a real answer, and `strategies_fired` from a production answer. Re-check after #801 is fixed: ask one question on `/map/ask` as an admin, open the drawer, and confirm `cmap.answer_trace` has one row.
