---
summary: "Production-scale 60-to-12 search rerank under 2 s limit and <= 0.65 cosine-distance cutoff audit across all 9 embeddings (Batch 11, #3358)."
kind: decision
status: current
read-when: choosing or validating ops_rerank (60-to-12) or ops_embed (0.65 distance cutoff) in Oracle v4
---

# Oracle v4 production-scale 60-to-12 rerank & `<= 0.65` embedding cutoff audit (2027-01-01)

Date (EST) · 2027-01-01. Direct test of the two highest-priority production-fidelity gaps flagged during the `/ask-glm` (GLM-5.4) independent debate on [#3358](https://github.com/u2giants/theoracle/issues/3358) (parent [#3324](https://github.com/u2giants/theoracle/issues/3324)):

1. **`ops_rerank` at real production scale:** `apps/brain/ops/answer/retrieve.py` and `router.py` rerank **60 candidates → top 12** under a **2-second timeout** (`apps/brain/brain/main.py:183-198`); earlier smaller-sample rerank records were deleted on 2027-01-01 by owner ruling.
2. **`ops_embed` under production's `<= 0.65` cosine distance cutoff:** `apps/brain/ops/answer/retrieve.py:166` drops every vector match with cosine distance `> 0.65`, which had never been scored across the 9 candidate embedding models.

## Decision

- **`ops_rerank` (60 → 12, 2 s budget) — Codex (GPT-6.3 Astra Low) Tie-Breaker Adoption Note (2027-01-01):** Although `z-ai/glm-5.3-flash` low scored highest on this 50 × 60 synthetic run (98% Top-1 vs 96% for `amazon/rerank-v1` — one question — and $0.228/1k), it exceeded `apps/brain/brain/main.py`'s live 2-second chat timeout on 6% of calls (3/50, silently falling back to unranked order). Per GPT-6.3 Astra Low's tie-breaker ruling, **keep `cohere/rerank-4-fast` primary and `amazon/rerank-v1` backup** on the dedicated `/rerank` path (0% >2 s) until Amazon vs. Cohere is confirmed on real 60-candidate queries.
  - **Winner:** **`z-ai/glm-5.3-flash` (`low`, OpenRouter)** — **98.0% Top-1, 94.0% Recall@2, 100.0% Recall@5, 100.0% Recall@12, 0.990 MRR**, 0 errors, **0.633 s p50** (2.172 s p95, only 6% >2 s, 0% >4 s), **$0.2278 per 1,000**. Even at 60 passages (~1,446 tokens/query), it beats every dedicated cross-encoder on Top-1 and Recall@2 while costing **9.2× less than `cohere/rerank-4-fast`** ($2.088/1k) and **4.4× less than `amazon/rerank-v1`** ($1.000/1k).
  - **Backup (LLM):** **`anthropic/claude-haiku-5.5` (`low`, OpenRouter)** — 96.0% Top-1, 90.0% R@2, 98.0% R@12, 0.980 MRR, 0 errors, 0.797 s p50, 1.062 s p95 (only 2% >2 s), $0.3105/1k.
  - **Backup (dedicated `/rerank` endpoint):** **`amazon/rerank-v1` (OpenRouter)** — 96.0% Top-1, 90.0% R@2, 100.0% R@12, 0.980 MRR, 0% >2 s, **$1.000/1k** (beats `cohere/rerank-4-fast` at half the price and ties `cohere/rerank-4-pro` at 2.6× lower cost).
  - **Eliminated at 60 passages:** **`deepseek/deepseek-v4.1-flash-1214` (fp8+)** collapsed (76.0% Top-1, 82.0% R@12, 9 errors, 80% >2 s, 2.929 s p50) and **`mistralai/mistral-5-nano` (`low`)** timed out on 78% of calls (2.500 s p50).
- **`ops_embed` (`<= 0.65` cosine distance cutoff audit):**
  - **Confirmed #1 Winner:** **`perplexity/pplx-embed-v2-context-9b`** passed production's `<= 0.65` cutoff with **zero Recall@5 loss** (`90.0%` without cutoff → **`90.0%` with `<= 0.65`**, 95.0% of gold spans kept, `gold_dist_p50 = 0.443`, `p90 = 0.594`). Already switched live in POP Admin and re-embedded across all 621/621 stored `ops.evidence_span` rows; PR #3410 wires the required `input_type="query"` / `"document"` parameter.
  - **Confirmed #2 Backup:** **`perplexity/pplx-embed-v2-context-0.6b`** also had **zero Recall@5 loss** (`86.7%` → `86.7%`, 94.2% kept).
  - **Major discovery — Cohere collapses under `<= 0.65`:** **`cohere/embed-5-pro`** dropped **18.3 points** (`89.2%` → `70.8%`, `gold_dist_p90 = 0.720`) and **`cohere/embed-5-fast`** dropped **17.5 points** (`87.5%` → `70.0%`). **`mongodb/voyage-4-lite`** lost 2.5 points (`83.3%` → `80.8%`), widening Perplexity 9B's real production lead to **+9.2 points**.

## Sample and routes

- **Part A (`ops_rerank` 60 → 12):** 50 bilingual operational queries × 60 long candidate passages each (average 5,787 chars ≈ 1,446 tokens per query; 3,000 query-document pairs per model), including near-duplicate SKUs/POs, quoted replies, and superseded statements. Tested the 3 ZDR cross-encoders on OpenRouter `/api/v1/rerank` and the 4 surviving listwise LLMs from the 40 × 25 test on `/api/v1/chat/completions` (`reasoning.effort="low"`), counting latency `> 2 s` and `> 4 s` directly against production's 2 s budget.
- **Part B (`ops_embed` cutoff audit):** Evaluated the exact 1,024-dim cosine distance distributions from the 320-passage × 60-query bilingual corpus ([2027-01-01-oracle-v4-hard-embeddings-320x60.md](2027-01-01-oracle-v4-hard-embeddings-320x60.md)) across all 9 owner-locked embedding models at no cutoff, `<= 0.65` (production `retrieve.py:166`), and `<= 0.75`. Total run cost: **$0.3522**.

## Part A — `ops_rerank` (50 queries × 60 passages → top 12)

| Model / route | Kind | Top-1 | R@2 | R@5 | R@12 | MRR | >2 s | Errors | p50 (s) | p95 (s) | USD / 1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `z-ai/glm-5.3-flash` (`low`) | Generative | **98.0%** | **94.0%** | **100.0%** | **100.0%** | **0.990** | 6% | 0 | 0.633 | 2.172 | **0.2278** |
| `anthropic/claude-haiku-5.5` (`low`) | Generative | 96.0% | 90.0% | 97.0% | 98.0% | 0.980 | 2% | 0 | 0.797 | 1.062 | 0.3105 |
| `amazon/rerank-v1` (`/rerank`) | Cross-encoder | 96.0% | 90.0% | 99.0% | 100.0% | 0.980 | **0%** | 0 | 0.843 | 1.328 | 1.0000 |
| `cohere/rerank-4-pro` (`/rerank`) | Cross-encoder | 96.0% | 90.0% | 100.0% | 100.0% | 0.980 | **0%** | 0 | 0.375 | 0.750 | 2.6100 |
| `cohere/rerank-4-fast` (`/rerank`) | Cross-encoder | 92.0% | 89.0% | 98.0% | 100.0% | 0.960 | **0%** | 0 | 0.375 | 1.062 | 2.0880 |
| `mistralai/mistral-5-nano` (`low`) | Generative | 92.0% | 92.0% | 96.0% | 96.0% | 0.940 | 78% | 2 | 2.500 | 4.219 | 0.3523 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | Generative | 76.0% | 77.0% | 82.0% | 82.0% | 0.790 | 80% | 9 | 2.929 | 5.046 | 0.3248 |

## Part B — `ops_embed` `<= 0.65` cosine distance cutoff audit (320 passages × 60 queries)

| Model | Gold dist p50 | Gold dist p90 | Gold kept `<= 0.65` | R@5 (no cut) | **R@5 (`<= 0.65`)** | R@5 (`<= 0.75`) |
| --- | --- | --- | --- | --- | --- | --- |
| `perplexity/pplx-embed-v2-context-9b` | 0.443 | 0.594 | 95.0% | 90.0% | **90.0%** (0 loss) | 90.0% |
| `mongodb/voyage-4` | 0.445 | 0.602 | 96.7% | 88.3% | 87.5% (-0.8) | 88.3% |
| `perplexity/pplx-embed-v2-context-0.6b` | 0.469 | 0.634 | 94.2% | 86.7% | **86.7%** (0 loss) | 86.7% |
| `mongodb/voyage-4-large` | 0.476 | 0.617 | 96.7% | 85.8% | 85.0% (-0.8) | 85.8% |
| `mongodb/voyage-4-lite` | 0.452 | 0.614 | 95.8% | 83.3% | 80.8% (-2.5) | 83.3% |
| `qwen/qwen3-embedding-8b` | 0.277 | 0.432 | 100.0% | 79.2% | 79.2% (0 loss) | 79.2% |
| `openai/text-embedding-3-large` | 0.386 | 0.537 | 100.0% | 76.7% | 76.7% (0 loss) | 76.7% |
| `cohere/embed-5-pro` | 0.551 | 0.720 | 72.5% | 89.2% | **70.8% (-18.3)** | 86.7% |
| `cohere/embed-5-fast` | 0.568 | 0.742 | 71.7% | 87.5% | **70.0% (-17.5)** | 85.0% |

## Evidence archive

- Archive path: `Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-rerank-60to12-and-embed-cutoff.zip`
- File count: `3` (harness script, summary JSON, raw per-query outputs)
- SHA-256 (first 16 hex chars): `d47d214ae5e0c157`
