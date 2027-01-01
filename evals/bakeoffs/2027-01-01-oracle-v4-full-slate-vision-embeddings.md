---
summary: "Full-slate Stage 7B.2 vision and embeddings (superseded by harder 2027-01-01 runs)."
kind: decision
status: stale
read-when: choosing an Oracle v4 standard vision, swimlane diagram vision, or embedding model
---

# Oracle v4 full-slate vision and embeddings (2027-01-01)

> **Superseded (2027-01-01):** All three sections below are superseded by harder follow-up runs on the same day: (1) `ops_vision_standard` by the 12-document × 60-field stress test in [2027-01-01-oracle-v4-hard-vision-std-12x5.md](2027-01-01-oracle-v4-hard-vision-std-12x5.md), where `meta/muse-ember-1.1` low won 60/60 on both passes and `google/gemma-4-31b-it` dropped to 56–58/60; (2) `ops_vision_diagram` by [2027-01-01-oracle-v4-gina-14lane-swimlane-vision.md](2027-01-01-oracle-v4-gina-14lane-swimlane-vision.md) on POP's real 14-lane workflow diagram, where `anthropic/claude-sonnet-5.6` low won 22/22 and `stepfun/step-5` collapsed to 50–55%; and (3) `ops_embed` by the hard 320×60 bilingual benchmark in [2027-01-01-oracle-v4-hard-embeddings-320x60.md](2027-01-01-oracle-v4-hard-embeddings-320x60.md) plus the `<= 0.65` cutoff audit in [2027-01-01-oracle-v4-rerank-60to12-and-embed-cutoff.md](2027-01-01-oracle-v4-rerank-60to12-and-embed-cutoff.md), where `perplexity/pplx-embed-v2-context-9b` won #1 with zero recall loss under production's cutoff.

Date (EST) · 2027-01-01. Re-run of the owner-locked slates in [Stage 7B.1](../../plan_oracle_greenfield_operational_brain.md) ([#3358](https://github.com/u2giants/theoracle/issues/3358), parent [#3324](https://github.com/u2giants/theoracle/issues/3324)), superseding [2026-12-31-oracle-v4-vision-and-embeddings.md](2026-12-31-oracle-v4-vision-and-embeddings.md) by testing every exact owner-specified route (Straitly direct, cheapest DeepSeek fp8, OpenRouter Batch API) across two full passes at uniform token budgets.

## Decision

- **Standard vision (`ops_vision_standard`).** Keep `google/gemma-4-31b-it` first (100% / 100%, 0.681 s p50, $0.0645 per 1,000). Back up with `mistralai/mistral-5-flash` (100% / 100%, 2.041 s p50, $0.2521/1k) or `xiaomi/mimo-v2.6-flash` (100% / 100%, 9.030 s p50, $0.1143/1k). `meta-llama/muse-spark-1.3-contributor` returned HTTP 502 upstream unavailable on all 6 Straitly calls; non-contributor `meta-llama/muse-spark-1.3` on Straitly scored 66.7% / 93.3% at 11.34 s p50 and $10.21/1k. DeepSeek cheapest fp8 scored 66.7% / 66.7%.
- **Difficult vision — swimlane diagrams (`ops_vision_diagram`).** Keep `stepfun/step-5` low first (100% / 100%, 0.637 s p50, $0.7936/1k). Back up with Straitly `gemini-3.8-flash` medium (100% / 100%, 1.728 s p50, $1.4307/1k; high also scored 100% / 100% at $1.4892/1k). Every configuration reached 100% / 100% once given a uniform 2,400-token cap. OpenRouter Batch API accepted `qwen/qwen3.8-max-0902:batch` (HTTP 202 async 24h job); synchronous `qwen/qwen3.8-max-0902` scored 100% / 100% at 8.45 s p50 and $6.45/1k.
- **Embeddings (`ops_embed`).** Keep `mongodb/voyage-4-lite` (1024-dim lock, 100% / 100% Recall@1, 1.000 MRR, 2/2 cross-lingual EN→zh-CN, 0.214 s p50, $0.000019 per 2-pass batch). Back up with `perplexity/pplx-embed-v2-context-0.6b` (0.180 s, $0.000020) or `qwen/qwen3-embedding-8b` (1.376 s, $0.000010). All nine models tied at 100% / 100% and fit the 1024-dim lock.

## Sample and routes

- `ops_vision_standard`: all 3 rendered POP tech-pack / PO / pre-pack ratio sheets × 2 passes (15 expected fields per pass), uniform `max_tokens=1800`. Straitly calls used `https://api.straitly.ai/v1/chat/completions`; DeepSeek pinned `provider.quantizations=["fp8"]` with `provider.sort="price"`.
- `ops_vision_diagram`: both 4-lane swimlane process diagrams × 2 passes (10 expected fields per pass), uniform `max_tokens=2400`. `gemini-3.8-flash` low/medium/high ran directly via Straitly (`reasoning_effort`). `qwen/qwen3.8-max-0902:batch` is batch-only on OpenRouter (`AlibabaBatchAdapter`) and was submitted via `POST /api/v1/batches` (`HTTP 202`, async 24h); synchronous `qwen/qwen3.8-max-0902` supplied immediate accuracy numbers.
- `ops_embed`: 12 bilingual EN/zh-CN operational documents (including near-duplicate SKU/PO/container distractors) and 8 queries (including cross-lingual EN→zh-CN) × 2 passes, requesting `dimensions=1024` (and `input_type="document"`/`"query"` for Perplexity). Total Batch 4 cost: **$0.1597**.

## ops_vision_standard (3 images × 2 passes, 1,800-token cap)

| Model / route | Acc P1 / P2 | Errors | p50 (s) | p95 (s) | USD/1,000 | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| `google/gemma-4-31b-it` (OpenRouter) | **100.0% / 100.0%** | 0 | 0.681 | 0.770 | 0.0645 | Winner |
| `mistralai/mistral-5-flash` (OpenRouter, low) | **100.0% / 100.0%** | 0 | 2.041 | 3.269 | 0.2521 | Backup |
| `xiaomi/mimo-v2.6-flash` (OpenRouter, low) | **100.0% / 100.0%** | 0 | 9.030 | 16.683 | 0.1143 | Backup (slower) |
| `meta/muse-ember-1.1` (OpenRouter, low) | 93.3% / 93.3% | 0 | 1.409 | 1.912 | 0.2214 | |
| `z-ai/glm-5.3-flash` (OpenRouter, low) | 93.3% / 86.7% | 0 | 0.596 | 0.755 | 0.0734 | |
| `deepseek/deepseek-v4.1-flash-1214` (OpenRouter cheapest fp8, low) | 66.7% / 66.7% | 0 | 3.386 | 9.468 | 0.1729 | |
| `meta-llama/muse-spark-1.3-contributor` (Straitly) | 0.0% / 0.0% | 6 | 6.766 | 7.193 | 0.0000 | HTTP 502 upstream unavailable |
| `meta-llama/muse-spark-1.3` (Straitly reference) | 66.7% / 93.3% | 0 | 11.343 | 16.808 | 10.2130 | Non-contributor fallback ref |

## ops_vision_diagram (2 swimlane diagrams × 2 passes, 2,400-token cap)

| Model / route / effort | Acc P1 / P2 | Errors | p50 (s) | p95 (s) | USD/1,000 | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| `stepfun/step-5` (OpenRouter, low) | **100.0% / 100.0%** | 0 | 0.637 | 0.677 | 0.7936 | Winner |
| `gemini-3.8-flash` (Straitly, medium) | **100.0% / 100.0%** | 0 | 1.728 | 19.217 | 1.4307 | Backup |
| `gemini-3.8-flash` (Straitly, high) | **100.0% / 100.0%** | 0 | 1.631 | 13.551 | 1.4892 | |
| `anthropic/claude-sonnet-5.6` (OpenRouter, low) | **100.0% / 100.0%** | 0 | 2.191 | 2.267 | 3.6467 | |
| `qwen/qwen3.5-397b-a17b` (OpenRouter, low) | **100.0% / 100.0%** | 0 | 20.306 | 37.813 | 3.6663 | |
| `gemini-3.8-flash` (Straitly, low) | **100.0% / 100.0%** | 0 | 14.238 | 17.282 | 5.6376 | |
| `qwen/qwen3.8-max-0902` (OpenRouter sync, low) | **100.0% / 100.0%** | 0 | 8.451 | 11.874 | 6.4464 | `:batch` accepted HTTP 202 async |

## ops_embed (all 9 models × 2 passes, 12-doc corpus with near-duplicate distractors)

| Model | Dim | 1024 lock | Recall@1 P1 / P2 | MRR | EN→zh-CN | Errors | p50 (s) | 2-pass USD |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `mongodb/voyage-4-lite` | 1024 | Yes | **100% / 100%** | 1.000 | 2 / 2 | 0 | 0.214 | 0.000019 |
| `perplexity/pplx-embed-v2-context-0.6b` | 1024 | Yes | **100% / 100%** | 1.000 | 2 / 2 | 0 | 0.180 | 0.000020 |
| `qwen/qwen3-embedding-8b` | 1024 | Yes | **100% / 100%** | 1.000 | 2 / 2 | 0 | 1.376 | 0.000010 |
| `mongodb/voyage-4` | 1024 | Yes | **100% / 100%** | 1.000 | 2 / 2 | 0 | 0.199 | 0.000057 |
| `cohere/embed-5-fast` | 1024 | Yes | **100% / 100%** | 1.000 | 2 / 2 | 0 | 0.346 | 0.000079 |
| `cohere/embed-5-pro` | 1024 | Yes | **100% / 100%** | 1.000 | 2 / 2 | 0 | 0.301 | 0.000098 |
| `mongodb/voyage-4-large` | 1024 | Yes | **100% / 100%** | 1.000 | 2 / 2 | 0 | 0.258 | 0.000113 |
| `openai/text-embedding-3-large` | 1024 | Yes | **100% / 100%** | 1.000 | 2 / 2 | 0 | 0.287 | 0.000114 |
| `perplexity/pplx-embed-v2-context-9b` | 1024 | Yes | **100% / 100%** | 1.000 | 2 / 2 | 0 | 0.237 | 0.000119 |

## Evidence archive

- `Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-full-slate-vision-embeddings.zip` · 3 files, SHA-256 starts `bf0d6847fa3bc976`.
