---
summary: "Verified 2027-01-01 official pricing across all 35 Oracle v4 bake-off candidates, tiebreaker updates, 2-step triage recommendation, and langchain/raven-1 ruling."
kind: decision
status: current
read-when: breaking score ties by official pricing, configuring POP Admin seats, or evaluating langchain/raven-1
---

# Oracle v4 verified pricing tiebreakers, 2-step triage, and Raven-1 ruling (2027-01-01)

> **Update (2027-01-01):** Item 3 below (keeping `mongodb/voyage-4-lite` on `ops_embed`) is superseded by [2027-01-01-oracle-v4-hard-embeddings-320x60.md](2027-01-01-oracle-v4-hard-embeddings-320x60.md) and the `<= 0.65` cutoff audit in [2027-01-01-oracle-v4-rerank-60to12-and-embed-cutoff.md](2027-01-01-oracle-v4-rerank-60to12-and-embed-cutoff.md); per Albert's approval, `ops_embed` switched live to `perplexity/pplx-embed-v2-context-9b` (backup `perplexity/pplx-embed-v2-context-0.6b`) and all 621 stored `ops.evidence_span` passages were re-embedded.

Date (EST) · 2027-01-01. Consolidates live official pricing pulled from OpenRouter (`/api/v1/models`, `/api/v1/embeddings/models`), Straitly (`/api/catalog`), Nace, SubQ, ScaleDown, Cohere/Amazon, and LangChain Raven-1, and applies verified pricing as the tiebreaker across all tied or within-margin-of-error Oracle v4 seats ([#3324](https://github.com/u2giants/theoracle/issues/3324), [#3358](https://github.com/u2giants/theoracle/issues/3358)).

## Decision

1. **Direct-provider price corrections:** Earlier Stage 7B tables used conservative placeholder estimates for direct APIs that omit `usage.cost`. Official verified list prices are substantially lower: `nace/drex-max-v2.5` = **$0.035/M input** ($0 output), `subq/subq-snap-1.3` = **$0.040/M input** ($0 output), `subq/subq-savant-1.5` = **$0.10/M in / $0.50/M out**, and Straitly `gemini-3.8-flash` = **$0.60/M in / $3.00/M out** (vs. $1.65/$8.25 on OpenRouter).
2. **Decision-seat tiebreakers (when scores tie at 100% or within margin of error):**
   - `liquid/d1.3-ultra` ($0.042/M, OpenRouter ZDR) **remains #1 overall** on all 8 decision-won seats because OpenRouter's decision wrapper uses fewer template tokens (~135 vs. ~185 on direct `/v1/systemone`), keeping realized cost lowest ($0.0045–$0.0086/1k) and latency fastest (0.12 s p50).
   - **Backups change:** `nace/drex-max-v2.5` ($0.0054–$0.0092/1k, 0.24 s) and `subq/subq-snap-1.3` ($0.0062–$0.0105/1k, 0.14 s, 4M context) replace `google/gemini-decision-2` ($0.100/M, $0.0144–$0.0255/1k — 2.5× pricier and weaker on blind verify & credential screen) as top backups across decision-first seats, blind verification, and credential screening.
   - `tencent/hy4.1-flash` ($0.035/M in / $0.1405/M out) ties on raw cost ($0.0043–$0.0055/1k) on 6 binary/routing gates, but is ~10× slower (1.5 s vs 0.12 s) and carries free-text formatting risk.
3. **Embeddings tiebreaker (all 9 tied at 100% / 100% R@1 on 1,024-dim lock):** By pure price, `qwen/qwen3-embedding-8b` ($0.010/M) is cheapest (2× cheaper, slower at 1.38 s p50); `mongodb/voyage-4-lite` ($0.020/M, 0.21 s p50) and `perplexity/pplx-embed-v2-context-0.6b` ($0.020/M, 0.18 s p50) tie for cheapest fast embedder. Keep `mongodb/voyage-4-lite` live to avoid re-embedding the corpus.
4. **Two-step front-door triage (`ops_triage`):** Recommended. Run `liquid/d1.3-ultra` first as a fast, zero-leak privacy gate (~$0.004/1k, 0.12 s) so private/HR/medical/pay messages are quarantined immediately before any generative LLM sees them; then run a single-call generative LLM (`z-ai/glm-5.3-flash` low at $0.0167/1k or `anthropic/claude-haiku-5.5` low at $0.0310/1k) on clear non-private messages for the 3 operational fields (`is_operations`, `business_domain`, `is_automated_alert`).
5. **`langchain/raven-1` ruling:** Reject for all 15 live Oracle v4 production seats ($0.75 per 1,000 requests base fee + $0.0025/M first 200K / $0.0005/M above 200K; trained for multi-turn AI agent tool trajectories, not POP operational records, and ~100× pricier per call than `d1.3-ultra`). Reserve strictly as an optional offline engineering tool for evaluating long multi-turn AI session logs or Oracle interview-bot transcripts up to 5M tokens.

## Verified official pricing table (2027-01-01)

| Slate | Model | Route | Input ($/1M) | Output ($/1M) | Notes |
| --- | --- | --- | --- | --- | --- |
| Decision | `nace/drex-max-v2.5` | Nace direct | 0.035 | 0.000 | Cheapest per-token decision model; avoid high burst fan-out |
| Decision | `subq/subq-snap-1.3` | SubQ direct | 0.040 | 0.000 | 4M context window |
| Decision | `liquid/d1.3-ultra` | OpenRouter ZDR | 0.042 | 0.000 | Lowest realized $/1k on short prompts; fastest (0.12 s) |
| Decision | `scaledown/classify` | ScaleDown direct | 0.050 | 0.000 | Batch endpoint (~1.4 s/item) |
| Decision | `google/gemini-decision-2` | OpenRouter ZDR | 0.100 | 0.000 | 2.4× pricier than d1.3-ultra |
| Generative | `tencent/hy4.1-flash` | OpenRouter ZDR | 0.035 | 0.1405 | Slowest cheap gen (~1.5 s); 6 errors on 40×25 rerank |
| Generative | `mistralai/mistral-5-nano` | OpenRouter ZDR | 0.042 | 0.120 | Strong rerank (96.9% R@2); missed 1 private on triage |
| Generative | `z-ai/glm-5.3-flash` | OpenRouter ZDR | 0.075 | 0.250 | **Winner** on 40×25 rerank & summarize; Straitly $0.12/$0.40 |
| Generative | `meta/muse-ember-1.1` | OpenRouter ZDR | 0.070 | 0.350 | High parse errors on large rerank |
| Generative | `mistralai/mistral-5-flash` | OpenRouter ZDR | 0.084 | 0.240 | Standard vision backup |
| Generative | `openai/gpt-6-luna` | OpenRouter ZDR | 0.100 | 0.500 | Straitly $0.08/$0.40 |
| Generative | `anthropic/claude-haiku-5.5` | OpenRouter ZDR | 0.100 | 0.500 | Top 4-field triage & rerank backup |
| Generative | `subq/subq-savant-1.5` | SubQ direct | 0.100 | 0.500 | 4M context window (cached in $0.01/M) |
| Generative | `deepseek/deepseek-v4.1-flash-1214` | OpenRouter fp8+ | 0.150 | 0.600 | Non-4-bit pinned; Straitly $0.12/$0.48 |
| Vision Std | `google/gemma-4-31b-it` | OpenRouter | 0.059 | 0.098 | **Winner** (100%, 0.68 s); Straitly $0.104/$0.304 |
| Vision Std | `meta-llama/muse-spark-1.3-contributor` | Straitly | 0.080 | 0.160 | Returned HTTP 502 upstream unavailable |
| Vision Std | `xiaomi/mimo-v2.6-flash` | OpenRouter | 0.140 | 0.280 | 100% accurate, slower (9.0 s) |
| Vision Hard | `qwen/qwen3.5-397b-a17b` | OpenRouter | 0.500 | 3.600 | Straitly $0.138/$0.826; scored 63.6% on 14-lane diagram |
| Vision Hard | `gemini-3.8-flash` | Straitly | 0.600 | 3.000 | **Best value** on 14-lane diagram (95.5–100%); OR $1.65/$8.25 |
| Vision Hard | `stepfun/step-5` | OpenRouter | 1.000 | 2.700 | Failed real 14-lane diagram (50–55%) |
| Vision Hard | `qwen/qwen3.8-max-0902:batch` | OpenRouter Batch | 1.150 | 3.450 | Batch job failed; sync $2.00/$6.00 (Straitly $1.60/$4.80) |
| Vision Hard | `anthropic/claude-sonnet-5.6` | OpenRouter ZDR | 2.000 | 10.000 | **Winner** on 14-lane diagram (100% / 100%, 7.0 s) |
| Embedding | `qwen/qwen3-embedding-8b` | OpenRouter | 0.010 | 0.000 | Cheapest (1.38 s p50) |
| Embedding | `mongodb/voyage-4-lite` | OpenRouter | 0.020 | 0.000 | **Live winner** (0.21 s p50, 1024-dim lock) |
| Embedding | `perplexity/pplx-embed-v2-context-0.6b` | OpenRouter | 0.020 | 0.000 | Tied fast backup (0.18 s p50) |
| Embedding | `mongodb/voyage-4` | OpenRouter | 0.060 | 0.000 | |
| Embedding | `cohere/embed-5-fast` | OpenRouter | 0.080 | 0.000 | |
| Embedding | `mongodb/voyage-4-large` | OpenRouter | 0.120 | 0.000 | |
| Embedding | `perplexity/pplx-embed-v2-context-9b` | OpenRouter | 0.120 | 0.000 | |
| Embedding | `cohere/embed-5-pro` | OpenRouter | 0.120 | 0.000 | |
| Embedding | `openai/text-embedding-3-large` | OpenRouter | 0.130 | 0.000 | |
| Rerank | `amazon/rerank-v1` | OpenRouter ZDR | — | — | Flat **$1.00 / 1,000 searches** |
| Rerank | `cohere/rerank-4-fast` | OpenRouter ZDR | — | — | Flat **$2.00 / 1,000 searches** |
| Rerank | `cohere/rerank-4-pro` | OpenRouter ZDR | — | — | Flat **~$2.50 / 1,000 searches** |
| ScaleDown | `scaledown/extract` & `summarize` | ScaleDown direct | 0.050 | 0.000 | ~20 s p50; summarize beaten 8/8 vs 5/8 by `glm-5.3-flash` |
| Trajectory | `langchain/raven-1` | OpenRouter Decisions | 0.0025 | 0.000 | + **$0.75 / 1,000 requests base fee**; 5M ctx; offline session audits only |

## Evidence archive

- Live pricing snapshot verified 2027-01-01 EST from OpenRouter `/api/v1/models`, `/api/v1/embeddings/models`, Straitly `/api/catalog`, Nace, SubQ, ScaleDown, Cohere/Amazon, and LangChain documentation, paired with the SHA-256-verified zips logged in the six `2027-01-01-oracle-v4-*.md` bake-off records.
