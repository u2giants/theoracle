---
summary: "Large 40x25 search reranking bake-off (2,000 query-doc pairs/model): glm-5.3-flash beats Cohere & Amazon cross-encoders on accuracy at 11x-23x lower cost."
kind: decision
status: current
read-when: choosing or verifying an Oracle v4 search reranking (ops_rerank) model
---

# Oracle v4 large search reranking bake-off — 40 × 25 (2027-01-01)

> **Update (2027-01-01):** Confirmed at full production scale (50 queries × 60 passages → top 12 under the 2 s budget) in [2027-01-01-oracle-v4-rerank-60to12-and-embed-cutoff.md](2027-01-01-oracle-v4-rerank-60to12-and-embed-cutoff.md): `z-ai/glm-5.3-flash` low remains #1 (98% Top-1, 94% R@2, 100% R@12, 0.633 s, $0.228/1k — 9.2× cheaper than Cohere and 4.4× cheaper than Amazon), `anthropic/claude-haiku-5.5` low and `amazon/rerank-v1` are backups, and `deepseek-1214` fp8+ and `mistral-5-nano` are eliminated at 60 passages due to 78–80% >2 s latency.

Date (EST) · 2027-01-01. Larger-sample verification requested by Albert to double-check the 68× cost gap seen on the small 6×8 test in [2027-01-01-oracle-v4-full-slate-extract-rerank-4m.md](2027-01-01-oracle-v4-full-slate-extract-rerank-4m.md), testing 15 models (3 cross-encoders, 9 generative LLMs, 3 pointwise decision models) on 40 realistic POP operational queries × 25 candidate passages each. Parent issue [#3324](https://github.com/u2giants/theoracle/issues/3324), child [#3358](https://github.com/u2giants/theoracle/issues/3358).

## Decision

- **Switch `ops_rerank` primary recommendation to `z-ai/glm-5.3-flash` (low, OpenRouter ZDR, listwise top-5 JSON).** Across 40 realistic EN/zh-CN/code queries × 25 candidate passages × 2 passes (2,000 scored pairs), `z-ai/glm-5.3-flash` low scored **100.0% Top-1, 1.000 MRR, 96.9% Recall@2, 100.0% Recall@3**, 0 errors, **0.484 s p50 / 0.922 s p95**, at **$0.0906 per 1,000 searches**. It beat all three dedicated cross-encoders on Top-1, MRR, Recall@2, Recall@3, and p95 latency while costing **23.0× less than `cohere/rerank-4-fast`** ($2.0825/1k) and **11.0× less than `amazon/rerank-v1`** ($1.0000/1k).
- **Backups:** **`anthropic/claude-haiku-5.5` low** (100.0% Top-1, 1.000 MRR, 96.3% R@2, 100.0% zh-CN R@2, 0.625 s p50, $0.1455/1k — 14.3× cheaper than Cohere) or **`deepseek/deepseek-v4.1-flash-1214` fp8+** (98.8% Top-1, 96.9% R@2, 98.8% R@3, $0.1373/1k). Keep `amazon/rerank-v1` ($1.00/1k) or `cohere/rerank-4-fast` ($2.08/1k) only if a non-JSON dedicated `/rerank` endpoint is required.
- **Why the gap was 68× earlier vs. 23× here (and ~10× at 60 passages):** `cohere/rerank-4-fast` ($0.002/search) and `amazon/rerank-v1` ($0.001/search) are **dedicated cross-encoder rerankers billed flat per search request**, not per-token decision models. At 8 short passages, per-token `glm-5.3-flash` cost $0.030/1k (68× cheaper than Cohere). At 25 realistic passages (~632 input tokens), it costs $0.0906/1k (**23× cheaper than Cohere, 11× cheaper than Amazon**). Even at Oracle's maximum 60 fused passages (~1,600 tokens), it projects to ~$0.20/1k (**~10× cheaper than Cohere, ~5× cheaper than Amazon**).
- **Pointwise decision models rejected for reranking:** `liquid/d1.3-ultra` (91.3% R@2, $0.1222/1k) and `subq/subq-snap-1.3` (91.3% R@2, $0.1644/1k) must re-send the query 25 times per search, making them both **more expensive and less accurate** than single-call listwise `glm-5.3-flash`; `nace/drex-max-v2.5` hit 520 rate-limit errors under 4-worker sustained pointwise fan-out.

## Sample, routes, and settings

- **Sample:** 40 deterministic POP operational scenarios (24 English, 8 Simplified Chinese, 8 exact SKU/PO/SO/container/HTS codes) × 25 multi-sentence candidate passages per query (2 gold answers + 5 hard near-miss distractors sharing similar codes/stages/brands + 18 realistic POP passages; avg 2,530 chars / ~632 tokens per query), deterministically shuffled, × 2 passes (2,000 scored query-passage pairs per model; `nace/drex-max-v2.5` and `subq/subq-snap-1.3` ran 1 full 40×25 pass = 1,000 pairs).
- **Routes:** Cross-encoders via OpenRouter ZDR `/api/v1/rerank`; generative LLMs via OpenRouter ZDR `/api/v1/chat/completions` (`max_tokens=1024`, DeepSeek pinned `fp8`/`bf16`/`fp16` only) and SubQ direct (`max_tokens=2048`); decision models via OpenRouter ZDR `/api/alpha/decisions`, Nace direct, and SubQ direct using verified official list rates ($0.035/M Nace, $0.040/M SubQ Snap, $0.10/$0.50 SubQ Savant). Total spend: **$0.6066**.

## Results (40 queries × 25 candidates × 2 passes)

| Model / setting | Kind | Top-1 | Recall@2 | Recall@3 | MRR | zh-CN R@2 | Errors | p50 (s) | p95 (s) | USD/1,000 | vs Cohere |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `z-ai/glm-5.3-flash` (low) | gen (listwise) | **100.0%** | **96.9%** | **100.0%** | **1.000** | 96.9% | 0 | 0.484 | **0.922** | **0.0906** | **23.0× cheaper** |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | gen (listwise) | 98.8% | **96.9%** | 98.8% | 0.994 | 96.9% | 0 | 2.094 | 3.735 | 0.1373 | 15.2× cheaper |
| `mistralai/mistral-5-nano` (low) | gen (listwise) | 97.5% | **96.9%** | **100.0%** | 0.988 | **100.0%** | 0 | 1.531 | 3.812 | 0.1694 | 12.3× cheaper |
| `anthropic/claude-haiku-5.5` (low) | gen (listwise) | **100.0%** | 96.3% | 96.3% | **1.000** | **100.0%** | 0 | 0.625 | 1.281 | 0.1455 | 14.3× cheaper |
| `openai/gpt-6-luna` (low) | gen (listwise) | 93.8% | 96.3% | **100.0%** | 0.969 | 93.8% | 0 | 1.422 | 3.218 | 0.1561 | 13.3× cheaper |
| `mistralai/mistral-5-flash` (low) | gen (listwise) | 96.3% | 95.0% | 98.1% | 0.979 | 90.6% | 0 | 2.054 | 3.954 | 0.2721 | 7.7× cheaper |
| `cohere/rerank-4-pro` | cross-encoder | 95.0% | 93.8% | 96.3% | 0.975 | **100.0%** | 0 | **0.351** | 1.031 | 2.6156 | 1.26× pricier |
| `subq/subq-savant-1.5` (low, direct) | gen (listwise) | 93.8% | 93.1% | 95.6% | 0.948 | 87.5% | 3 | 3.945 | 15.922 | 0.3187 | 6.5× cheaper |
| `cohere/rerank-4-fast` | cross-encoder | 97.5% | 92.5% | 97.5% | 0.988 | **100.0%** | 0 | 0.359 | 1.390 | 2.0825 | 1.0× baseline |
| `amazon/rerank-v1` | cross-encoder | 97.5% | 91.3% | 95.0% | 0.988 | **100.0%** | 0 | 0.516 | 1.172 | 1.0000 | 2.1× cheaper |
| `liquid/d1.3-ultra` (pointwise ×25) | decision | 95.0% | 91.3% | 97.5% | 0.971 | 87.5% | 0 | 0.481* | 0.569* | 0.1222 | 17.0× cheaper |
| `subq/subq-snap-1.3` (pointwise ×25, P1) | decision | 95.0% | 91.3% | 97.5% | 0.975 | 87.5% | 0 | 0.494* | 0.633* | 0.1644 | 12.7× cheaper |
| `tencent/hy4.1-flash` (off) | gen (listwise) | 91.3% | 90.6% | 91.3% | 0.913 | 93.8% | 6 | 0.812 | 11.906 | 0.0624 | 33.4× cheaper |
| `meta/muse-ember-1.1` (low) | gen (listwise) | 73.8% | 72.5% | 73.8% | 0.738 | 68.8% | 21 | 2.187 | 2.828 | 0.2940 | 7.1× cheaper |
| `nace/drex-max-v2.5` (pointwise ×25, P1) | decision | 52.5% | 52.5% | 56.3% | 0.606 | 50.0% | 520 | 3.117* | 4.104* | 0.0685 | rate-limited |

*\*Decision model latencies assume 8-way parallel calls across the 25 candidate passages.*

## Evidence archive

- `Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-large-rerank-40x25.zip` · 3 files, SHA-256 starts `5220248ee274f727`.
