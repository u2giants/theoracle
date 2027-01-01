---
summary: "Stage 7B.2 results for standard images, swimlane diagrams and nine bilingual 1,024-dimensional embedding models."
kind: decision
status: stale
read-when: choosing or verifying an Oracle v4 vision or embedding model
---

# Oracle v4 vision and embeddings (2026-12-31)

> **Superseded (2027-01-01):** Replaced by [2027-01-01-oracle-v4-full-slate-vision-embeddings.md](2027-01-01-oracle-v4-full-slate-vision-embeddings.md), which runs all 7 standard vision and 7 diagram configs at uniform high token caps on exact owner-locked routes (Straitly Gemini 3.8 Flash, Straitly Muse Spark Contributor, OpenRouter Qwen `:batch`) plus all 9 embeddings.

Date (EST) · 2026-12-31. Albert named the owner-locked slates in [Stage 7B.1](../../plan_oracle_greenfield_operational_brain.md) ([#3358](https://github.com/u2giants/theoracle/issues/3358), parent [#3324](https://github.com/u2giants/theoracle/issues/3324)).

## Decision

- **Standard vision.** Choose `google/gemma-4-31b-it` at 100%, 0.741 s p50 and $0.0671 per 1,000 reads. Keep `mistralai/mistral-5-flash` and `xiaomi/mimo-v2.6-flash` as backups after both scored 100% in the higher-budget supplement. GLM scored 90% on the supplement. The other perfect supplement runs gave no measured throughput advantage. Run a matched high-budget repeat before treating the rankings as a uniform seven-way comparison.
- **Swimlane diagrams.** Choose `stepfun/step-5` low at 100%, 0.877 s p50 and $0.7936 per 1,000 reads. Back up with `google/gemini-3.8-flash` low, also 100% in the initial run. Sonnet low also reached 100% with higher cost. The remaining four configurations recovered on the one-diagram supplement and have no matching two-diagram high-budget score. Verify the intended routes before adopting them.
- **Embeddings.** Keep `mongodb/voyage-4-lite` for live index continuity. Backups are `qwen/qwen3-embedding-8b` and `perplexity/pplx-embed-v2-context-0.6b`. All nine tied on measured relevance. The remaining candidates do not justify changing models on this evidence. Switching requires re-embedding both indexed documents and queries with the same model and validating the bilingual results.

## Sample and routes

The image harnesses score frozen image questions against expected answer fields. The seven standard model families and seven diagram configurations were represented. The measured routes differed from some owner-locked routes.
All image calls used OpenRouter `/api/v1/chat/completions`. They initially requested `provider.data_collection='deny'` and `provider.zdr=true`. The harness could retry a missing ZDR endpoint using data-collection deny alone. The aggregate cannot confirm ZDR for each row. Standard DeepSeek was pinned to fp8. The Muse Spark test was `meta/muse-spark-1.3` on OpenRouter, without a Straitly contributor route receipt. The Gemini diagram tests used OpenRouter, without Straitly route proof. Qwen Max was measured synchronously without the owner-locked `:batch` suffix.

Drex Max v2.5 and SubQ Snap 1.3 were absent from the OpenRouter catalog. Benchmark them when their direct Nace and SubQ seats are routed. Those are Decision slate gaps and do not change the image and embedding rows.

## ops_vision_standard

The initial comparison asked three frozen image questions with a 250-token cap. Effort was low where available, with no explicit setting for Gemma or GLM. The supplement used 1,800 tokens and low effort for six models on two image cases. Gemma's reported result is from the initial run. The higher cap gives thinking models room to return their answers. These are separate fixture runs, so stability on two identical passes was not measured. The wrong-field rate is 100% minus accuracy.

### Initial run

| Model / effort | Accuracy | Wrong fields / 15 | Errors | p50 (s) | p95 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- |
| `meta/muse-spark-1.3` | 0.00% | 15 | 0 | 0.88 | 0.935 | 1.874 |
| `z-ai/glm-5.3-flash` | 33.33% | 10 | 0 | 1.022 | 1.167 | 0.099 |
| `deepseek/deepseek-v4.1-flash-1214` | 0.00% | 15 | 0 | 0.988 | 1.124 | 0.1045 |
| `google/gemma-4-31b-it` | 100.00% | 0 | 0 | 0.741 | 1.07 | 0.0671 |
| `meta/muse-ember-1.1` | 0.00% | 15 | 0 | 0.644 | 0.68 | 0.1327 |
| `xiaomi/mimo-v2.6-flash` | 0.00% | 15 | 0 | 2.078 | 3.316 | 0.0682 |
| `mistralai/mistral-5-flash` | 66.67% | 5 | 0 | 1.426 | 1.652 | 0.2687 |

### High-budget supplement

| Model / effort | Accuracy | Wrong fields / 10 | Errors | p50 (s) | p95 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- |
| `meta/muse-spark-1.3` | 100.00% | 0 | 0 | 1.507 | 1.625 | 2.7224 |
| `z-ai/glm-5.3-flash` | 90.00% | 1 | 0 | 0.901 | 1.146 | 0.0765 |
| `deepseek/deepseek-v4.1-flash-1214` | 100.00% | 0 | 0 | 3.058 | 3.304 | 0.1221 |
| `meta/muse-ember-1.1` | 100.00% | 0 | 0 | 1.278 | 1.74 | 0.2459 |
| `xiaomi/mimo-v2.6-flash` | 100.00% | 0 | 0 | 1.905 | 1.925 | 0.0607 |
| `mistralai/mistral-5-flash` | 100.00% | 0 | 0 | 1.2 | 1.219 | 0.2233 |

## ops_vision_diagram

The initial comparison used two labelled swimlanes and a 400-token cap. The supplement gave four configurations 2,400 tokens on one swimlane. The rubric scores extracted fields, so 100% means every expected field matched. Wrong-field rate is 100% minus accuracy. Different case sets and budgets prevent a two-pass stability claim.

### Initial seven configurations

| Model / effort | Accuracy | Wrong fields / 10 | Errors | p50 (s) | p95 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- |
| `anthropic/claude-sonnet-5.6` low | 100.00% | 0 | 0 | 2.205 | 2.253 | 3.6491 |
| `qwen/qwen3.8-max-0902` low | 40.00% | 6 | 0 | 6.548 | 8.748 | 4.0402 |
| `google/gemini-3.8-flash` low | 100.00% | 0 | 0 | 2.895 | 3.25 | 1.8299 |
| `google/gemini-3.8-flash` medium | 0.00% | 10 | 0 | 3.12 | 3.499 | 2.3534 |
| `google/gemini-3.8-flash` high | 10.00% | 9 | 0 | 3.383 | 3.519 | 2.3534 |
| `stepfun/step-5` low | 100.00% | 0 | 0 | 0.877 | 1.116 | 0.7936 |
| `qwen/qwen3.5-397b-a17b` low | 0.00% | 10 | 0 | 5.912 | 8.657 | 2.0775 |

### High-budget supplement

| Model / effort | Accuracy | Wrong fields / 5 | Errors | Single run (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- |
| `google/gemini-3.8-flash` medium | 100.00% | 0 | 0 | 3.671 | 1.8006 |
| `google/gemini-3.8-flash` high | 100.00% | 0 | 0 | 6.583 | 4.4327 |
| `qwen/qwen3.8-max-0902` low | 100.00% | 0 | 0 | 20.073 | 13.0363 |
| `qwen/qwen3.5-397b-a17b` low | 100.00% | 0 | 0 | 6.71 | 4.2749 |

## ops_embed

Eight frozen documents and eight labelled queries per candidate. The expected document is the retrieval truth, including the English query whose relevant result is in zh-CN. All nine measured vectors were 1,024 dimensional and match the `halfvec(1024)` lock. OpenRouter `/api/v1/embeddings` requested 1,024 dimensions. The harness did not send chat-style retention flags on embedding calls. Perplexity's first calls returned HTTP 400 once per model. The supplement supplied `input_type='document'` and `input_type='query'` on separate calls and verified both models. Batch latency covers the measured request set for each row. The cost per 1,000 inputs is derived from 16 inputs per model. The bundle does not supply p50/p95 or a second successful pass.

| Model | Dimensions | Recall@1 | MRR | EN → zh-CN | Missed top hit / 8 | Errors (verified run) | Batch (s) | USD/batch | USD/1,000 inputs |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `perplexity/pplx-embed-v2-context-0.6b` | 1024 | 1.000 | 1.000 | Hit | 0 | 0 | 0.36 | 0.000008 | 0.000500 |
| `perplexity/pplx-embed-v2-context-9b` | 1024 | 1.000 | 1.000 | Hit | 0 | 0 | 0.269 | 0.000045 | 0.002813 |
| `mongodb/voyage-4-lite` | 1024 | 1.000 | 1.000 | Hit | 0 | 0 | 11.034 | 0.000007 | 0.000438 |
| `mongodb/voyage-4` | 1024 | 1.000 | 1.000 | Hit | 0 | 0 | 0.249 | 0.000022 | 0.001375 |
| `mongodb/voyage-4-large` | 1024 | 1.000 | 1.000 | Hit | 0 | 0 | 0.478 | 0.000043 | 0.002688 |
| `cohere/embed-5-fast` | 1024 | 1.000 | 1.000 | Hit | 0 | 0 | 0.258 | 0.000031 | 0.001937 |
| `cohere/embed-5-pro` | 1024 | 1.000 | 1.000 | Hit | 0 | 0 | 0.333 | 0.000038 | 0.002375 |
| `openai/text-embedding-3-large` | 1024 | 1.000 | 1.000 | Hit | 0 | 0 | 0.275 | 0.000045 | 0.002813 |
| `qwen/qwen3-embedding-8b` | 1024 | 1.000 | 1.000 | Hit | 0 | 0 | 0.322 | 0.000004 | 0.000250 |

## Evidence archive

- `Dropbox/ai/bake-offs/theoracle/2026-12-31-oracle-v4-stage7b-batch-d-fluff-private-vision-embed.zip` · 3 files, SHA-256 starts `19cc1bf2af28b439`.
- `Dropbox/ai/bake-offs/theoracle/2026-12-31-oracle-v4-stage7b-batch-d-supplement.zip` · 2 files, SHA-256 starts `45c8dd5f71912e19`.
