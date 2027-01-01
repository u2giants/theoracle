---
summary: "Stage 7B.2 extraction gate results for #3109 and Stage 7.1 ZDR cross-encoder results, plus the unchunked SubQ probe."
kind: decision
status: stale
read-when: choosing extraction or reranking models or deciding whether to widen historical backfill
---

# Oracle v4 extraction and reranking (2026-12-31)

> **Superseded (2027-01-01):** Replaced by [2027-01-01-oracle-v4-full-slate-extract-rerank-4m.md](2027-01-01-oracle-v4-full-slate-extract-rerank-4m.md), which adds ScaleDown Extract, ScaleDown Summarize, SubQ Savant 1.5, and all remaining owner-locked generative models, plus live 4M-context unchunked probes.

Date (EST) · 2026-12-31. Albert named the owner-locked slates in [Stage 7B.1](../../plan_oracle_greenfield_operational_brain.md) ([#3358](https://github.com/u2giants/theoracle/issues/3358), parent [#3324](https://github.com/u2giants/theoracle/issues/3324)).

## Decision

**No model qualified for unconstrained extraction.** The [#3109](https://github.com/u2giants/theoracle/issues/3109) §2a / Stage 5.1 gate requires at least 80% precision and 70% recall, and at most 5% empty-case false positives. Every model failed at least one limit on both passes. Step 5.1 also requires F1 of at least 0.65 each for requests, waits and ends. All measured wait F1 scores were zero.
`anthropic/claude-haiku-5.5` low is the best generative candidate to carry to the next trial on the combined precision, recall and empty-case limits. `levanto/sage2` has the lowest empty-case false-positive rate among non-generative extractors and is a comparison backup, with 27.27% recall. Reject all tested configurations for unconstrained adoption. The Stage 5.3 blind four-arm trial sets the historical backfill scope ([#3329](https://github.com/u2giants/theoracle/issues/3329)).

For Stage 7.1 reranking ([#3331](https://github.com/u2giants/theoracle/issues/3331)), use `cohere/rerank-4-fast` first for its lower median latency. `amazon/rerank-v1` is the backup, with equal quality, lower cost and comparable p95. `cohere/rerank-4-pro` adds cost and latency without improving this sample. Require live routing proof before wiring the result into cutover.

## ops_extract

Albert's Stage 7B.1 slate and the #3109 §2a extraction trial govern candidate selection.
The deterministic draw took 60 real messages collected on or after December 25 (50 email, 10 ClickUp), excluding retracted or dropped rows, quoted reply tails and duplicate cleaned text. The first 15 messages were practice. This measured draw is smaller than the 160-message Step 5.1 design. The scored portion was 45 sealed messages with 22 annotated verbatim spans. The harness kept exact source spans marked by both `anthropic/claude-haiku-5.5` low and `openai/gpt-6-luna` low, using a 0.4 word-overlap threshold within each observation kind. Both judges also competed, so the labels are model agreement rather than independent human truth. Sample and marks SHA-256 prefixes are `507f2a7111a19fcb` and `98c07c1f880aba0b`.

OpenRouter requests used `provider.data_collection='deny'` and `provider.zdr=true`. Specialized extractors used `/api/alpha/extractions`, and generative models used `/api/v1/chat/completions`. The table lists measured IDs. The measured `tencent/hy4-flash` differs from the Stage 7B.1 HY4.1 name. The low DeepSeek chat test did not pin quantization. Rows without a stated effort used the endpoint or model default. All paired values are pass 1 / pass 2. No configuration passed either pass.

| Model / setting | Precision | Recall | Empty-case FP | Right | Wrong | Missed | Non-verbatim | Request / wait / end F1 (P1 → P2) | Errors | p50 (s) | p95 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `levanto/sage2` | 66.67% / 66.67% | 27.27% / 27.27% | 0.81% / 0.81% | 6 / 6 | 3 / 3 | 16 / 16 | 0 / 0 | 0.4762 / 0.0000 / 0.0000 → 0.4762 / 0.0000 / 0.0000 | 0 | 0.645 | 0.849 | 0.5324 |
| `liquid/d1.2` | 34.09% / 30.95% | 68.18% / 59.09% | 10.89% / 10.89% | 15 / 13 | 29 / 29 | 7 / 9 | 0 / 0 | 0.5625 / 0.0000 / 0.6667 → 0.6061 / 0.0000 / 0.4000 | 0 | 0.141 | 0.176 | 0.016 |
| `cloudflare/clairic` | 29.63% / 29.63% | 36.36% / 36.36% | 6.05% / 6.05% | 8 / 8 | 19 / 19 | 14 / 14 | 0 / 0 | 0.4286 / 0.0000 / 0.2857 → 0.4286 / 0.0000 / 0.2857 | 0 | 1.046 | 1.671 | 0.7629 |
| `meta/muse-ember-1.1` (low) | 0.00% / 100.00% | 0.00% / 4.55% | 0.00% / 0.00% | 0 / 1 | 0 / 0 | 22 / 21 | 0 / 0 | 0.0000 / 0.0000 / 0.0000 → 0.1250 / 0.0000 / 0.0000 | 0 | 0.691 | 1.024 | 0.1394 |
| `z-ai/glm-5.3-flash` | 100.00% / 50.00% | 18.18% / 18.18% | 0.00% / 0.81% | 4 / 4 | 0 / 4 | 18 / 18 | 0 / 1 | 0.3333 / 0.0000 / 0.0000 → 0.2857 / 0.0000 / 0.4000 | 0 | 1.395 | 1.868 | 0.1395 |
| `deepseek/deepseek-v4.1-flash-1214` (low) | 41.18% / 43.75% | 31.82% / 31.82% | 2.82% / 2.02% | 7 / 7 | 10 / 9 | 15 / 15 | 0 / 0 | 0.4000 / 0.0000 / 0.2500 → 0.3846 / 0.0000 / 0.5000 | 0 | 1.203 | 2.002 | 0.1381 |
| `tencent/hy4-flash` (off) | 28.57% / 29.85% | 90.91% / 90.91% | 10.48% / 9.27% | 20 / 20 | 50 / 47 | 2 / 2 | 0 / 0 | 0.4912 / 0.0000 / 0.5333 → 0.4667 / 0.0000 / 0.5333 | 0 | 0.601 | 1.905 | 0.0342 |
| `openai/gpt-6-luna` (low) | 38.18% / 35.71% | 95.45% / 90.91% | 9.27% / 10.89% | 21 / 20 | 34 / 36 | 1 / 2 | 1 / 1 | 0.6383 / 0.0000 / 0.3750 → 0.6250 / 0.0000 / 0.3529 | 0 | 2.011 | 3.198 | 0.1172 |
| `anthropic/claude-haiku-5.5` (low) | 65.38% / 62.50% | 77.27% / 90.91% | 3.23% / 3.23% | 17 / 20 | 9 / 12 | 5 / 2 | 0 / 0 | 0.7742 / 0.0000 / 0.8889 → 0.7647 / 0.0000 / 0.8000 | 0 | 2.01 | 2.722 | 0.1981 |
| `mistralai/mistral-5-flash` (low) | 34.00% / 28.57% | 77.27% / 63.64% | 7.26% / 8.06% | 17 / 14 | 33 / 35 | 5 / 8 | 0 / 0 | 0.4898 / 0.0000 / 0.5333 → 0.4348 / 0.0000 / 0.4286 | 0 | 1.484 | 2.567 | 0.2472 |

**Unavailable.** ScaleDown Extract returned ReadTimeout / HTTP 403. Mistral 4 Nano did not exist in the checked OpenRouter catalog or web results and was skipped under #3109. Drex Max v2.5 and SubQ Snap 1.3 were absent from the OpenRouter catalog. Benchmark them when their direct Nace and SubQ seats are routed. Other configurations absent from the table have no measured extraction score.

## ops_rerank

Six labelled queries per pass, covering English, zh-CN and exact SKU, Customer PO number and Production PO lookup. The harness identifies the known relevant document in each candidate list. The OpenRouter `/api/v1/rerank` call requested the same retention controls above and ranked up to eight candidates. Each run repeated the same six queries. Perfect pooled Recall@2 and MRR mean every relevant item was first on both passes. Decision and generative rerankers have no score in this evidence.

| Model / setting | Recall@2 | MRR | Wrong top rank / 12 | Errors | p50 (s) | p95 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `cohere/rerank-4-fast` | 1.000 | 1.000 | 0 | 0 | 0.294 | 0.794 | 2.0833 |
| `cohere/rerank-4-pro` | 1.000 | 1.000 | 0 | 0 | 0.318 | 1.625 | 2.5833 |
| `amazon/rerank-v1` | 1.000 | 1.000 | 0 | 0 | 0.744 | 0.788 | 1.0 |

## Unchunked 4M-context probe

One frozen context and a known exact-answer key. The `subquadratic/subq-savant-1.5` OpenRouter chat probe returned the exact hit from 84,796 unchunked characters in **2.894 s** for **$0.000793** ($0.7930 per 1,000 at that input size), with zero errors. It requested the same retention flags and allowed a retry with data-collection deny alone if no ZDR endpoint was available. The aggregate has no final host receipt. One call supplies no repeat stability or latency percentiles. The 4M figure describes the model's context window. This probe measures the stated input length.

## Evidence archive

- `Dropbox/ai/bake-offs/theoracle/2026-12-31-ops-extract-3109-and-zdr-rerank.zip` · 3 files, SHA-256 starts `fc0767f6b9900c01`.
- `Dropbox/ai/bake-offs/theoracle/2026-12-31-oracle-v4-stage7b-batch-d-fluff-private-vision-embed.zip` · 3 files, SHA-256 starts `19cc1bf2af28b439`.
