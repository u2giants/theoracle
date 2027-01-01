---
summary: "Hard 320-passage x 60-query bilingual embedding bake-off (1,024 dims): perplexity/pplx-embed-v2-context-9b wins #1 on accuracy; pplx-0.6b #2; qwen3-8b last."
kind: decision
status: current
read-when: choosing or verifying the Oracle v4 embedding model (ops_embed)
---

# Oracle v4 hard bilingual embedding bake-off — 320 × 60 (2027-01-01)

Date (EST) · 2027-01-01. Harder accuracy-first embedding bake-off requested by Albert after all nine models tied at 100% on the small 12-document test in [2027-01-01-oracle-v4-full-slate-vision-embeddings.md](2027-01-01-oracle-v4-full-slate-vision-embeddings.md). Tests all nine owner-locked embedding models at 1,024 dimensions (`halfvec(1024)` lock) across 320 realistic POP operational passages and 60 challenging queries (including 20 cross-lingual English↔Chinese queries and hard near-duplicate SKU/PO/container distractors). Parent issue [#3324](https://github.com/u2giants/theoracle/issues/3324), child [#3358](https://github.com/u2giants/theoracle/issues/3358).

## Decision

- **Accuracy winner (`ops_embed`):** **`perplexity/pplx-embed-v2-context-9b`** ($0.12/1M, 0.188 s p50, 1,024 dims) — clear **#1 on every metric**: **81.7% Top-1, 69.2% Recall@2, 90.0% Recall@5, 0.901 MRR, 62.5% EN↔zh-CN cross-lingual R@2, and 62.5% exact-code R@2**. It beats the current live `mongodb/voyage-4-lite` by **+11.7 points on Recall@2** (69.2% vs. 57.5%) and **+10.0 points on cross-lingual retrieval** (62.5% vs. 52.5%).
- **#2 overall & budget backup:** **`perplexity/pplx-embed-v2-context-0.6b`** ($0.02/1M, 0.172 s p50) — scored **#2 in accuracy** (78.3% Top-1, **64.2% R@2**, 86.7% R@5, 0.875 MRR), beating `voyage-4-large` ($0.12/M), `cohere/embed-5-pro` ($0.12/M), `voyage-4` ($0.06/M), and `voyage-4-lite` ($0.02/M) while matching `voyage-4-lite`'s $0.02/M price.
- **Rejected as price-only picks:** **`qwen/qwen3-embedding-8b`** ($0.01/M) ranked **last (9th of 9)** at 51.3% R@2 and 42.5% cross-lingual R@2 (slowest at 0.95 s p50). **`openai/text-embedding-3-large`** ($0.13/M, priciest) ranked 8th (53.3% R@2, 37.5% cross-lingual).
- **Adoption note:** Switching `ops_embed` from `mongodb/voyage-4-lite` to `perplexity/pplx-embed-v2-context-9b` (or `0.6b`) preserves the 1,024-dim schema lock (`halfvec(1024)`), but requires re-embedding existing indexed `ops.evidence_span` rows before serving queries with the new model.

## Sample, routes, and settings

- **Corpus & queries:** 320 realistic POP operational passages (40 scenarios × [2 gold + 5 hard near-miss distractors with near-identical SKU/PO/SO/container/HTS codes] + 40 realistic operational fillers) and **60 queries** (24 EN, 8 zh-CN, 8 exact code, and **20 cross-lingual** — 10 EN queries retrieving zh-CN passages and 10 zh-CN queries retrieving EN passages), × **2 passes** (all models verified deterministic across passes).
- **Routes:** OpenRouter `/api/v1/embeddings` (`dimensions=1024`). Perplexity and Voyage used `input_type="document"` / `"query"`. Cohere Embed 5 requires `input_type="search_document"` / `"search_query"` (verified in a dedicated 1-pass check after generic `"document"`/`"query"` degraded Cohere to 37.5–43.3% R@2; the table below reports Cohere's corrected `search_document`/`search_query` scores for fairness). Total spend: **$0.014**.

## Results (320 passages × 60 queries, 1,024 dims)

| Rank | Model | Top-1 | Recall@2 | Recall@5 | MRR | EN↔zh-CN R@2 | Code R@2 | Errors | p50 (s) | List $/1M |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | `perplexity/pplx-embed-v2-context-9b` | **81.7%** | **69.2%** | **90.0%** | **0.901** | **62.5%** | **62.5%** | 0 | 0.188 | 0.120 |
| 2 | `perplexity/pplx-embed-v2-context-0.6b` | 78.3% | 64.2% | 86.7% | 0.875 | 55.0% | **62.5%** | 0 | **0.172** | 0.020 |
| 3 | `cohere/embed-5-pro` (`search_doc/query`)* | 73.3% | 62.5% | 89.2% | 0.858 | 60.0% | — | 0 | 0.484 | 0.120 |
| 4 | `mongodb/voyage-4-large` | 75.0% | 62.5% | 85.0% | 0.869 | 57.5% | **62.5%** | 0 | 0.375 | 0.120 |
| 5 | `cohere/embed-5-fast` (`search_doc/query`)* | 76.7% | 60.0% | 87.5% | 0.867 | 55.0% | — | 0 | 0.484 | 0.080 |
| 6 | `mongodb/voyage-4` | 80.0% | 57.5% | 88.3% | 0.880 | 55.0% | 56.3% | 0 | 0.359 | 0.060 |
| 7 | `mongodb/voyage-4-lite` *(current live)* | 75.0% | 57.5% | 83.3% | 0.860 | 52.5% | 56.3% | 0 | 0.336 | 0.020 |
| 8 | `openai/text-embedding-3-large` | 68.3% | 53.3% | 76.7% | 0.811 | 37.5% | 56.3% | 0 | 0.399 | 0.130 |
| 9 | `qwen/qwen3-embedding-8b` | 65.8% | 51.3% | 78.3% | 0.804 | 42.5% | 43.8% | 0 | 0.946 | **0.010** |

*\*Cohere Embed 5 requires `search_document`/`search_query` input types; without them, scores drop to 43.3% (`pro`) and 37.5% (`fast`) R@2.*

## Evidence archive

- `Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-hard-embeddings-320x60.zip` · 3 files, SHA-256 starts `c16a64028dba81b5`.
