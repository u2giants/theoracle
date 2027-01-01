---
summary: "Full-slate Stage 7B.2 results for ops_extract (#3109 real messages), ops_rerank (cross-encoders vs decision vs 11 LLMs), and 4M-context unchunked probes."
kind: decision
status: current
read-when: choosing an Oracle v4 extraction, reranking, or large-context unchunked model
---

# Oracle v4 full-slate extraction, reranking, and 4M-context probes (2027-01-01)

> **Update (2027-01-01):** The 6×8 `ops_rerank` section below is superseded by the larger 40×25 bake-off in [2027-01-01-oracle-v4-large-rerank-40x25.md](2027-01-01-oracle-v4-large-rerank-40x25.md), where `z-ai/glm-5.3-flash` low beat all three cross-encoders (100% Top-1, 96.9% R@2, 100% R@3) at 23× lower cost than Cohere and 11× lower cost than Amazon. Extraction and 4M-context sections remain current.

Date (EST) · 2027-01-01. Re-run of the full owner-locked Decision (5), Generative LLM (11), Cross-Encoder (3), and ScaleDown Extract slates in [Stage 7B.1](../../plan_oracle_greenfield_operational_brain.md) ([#3358](https://github.com/u2giants/theoracle/issues/3358), parent [#3324](https://github.com/u2giants/theoracle/issues/3324)), superseding [2026-12-31-oracle-v4-extract-3109-and-rerank.md](2026-12-31-oracle-v4-extract-3109-and-rerank.md).

## Decision

- **`ops_extract` (`#3109` §2a, 45 sealed real post-Dec-25 POP messages × 2 passes):** **No model passed the 4-gate `#3109` bar** (`>=80%` precision, `>=70%` recall, `F1 >= 0.65` on request/wait/end, `<=5%` empty-FP). Keep Stage 8.1 locked to Arm C + forward-only obligation tracking (zero bulk historical LLM extraction). **`scaledown/extract`** scored best on points (**-0.36**, precision 43.8%/53.9%, **only model under the 5% empty-FP gate** at 3.2%/2.4%, 0 non-verbatim errors, $0.0454/1k) though low recall (31.8%) and high latency (20.3 s p50); among generative LLMs, `anthropic/claude-haiku-5.5` low had the best recall/F1 balance (95.5%/90.9% recall, 45.7%/40.0% precision, -1.57 pts) and `subq/subq-savant-1.5` low led generative points (-1.30 pts).
- **`ops_rerank` (6 EN/zh-CN/SKU queries × 8 docs × 2 passes):** `cohere/rerank-4-fast` (1.000 R@2, 1.000 MRR, 0.316 s p50, $2.0667/1k) tied with **`z-ai/glm-5.3-flash` low** (1.000 R@2, 1.000 MRR, 0.330 s p50, **$0.0304/1k — 68× cheaper**) and **`anthropic/claude-haiku-5.5` low** (1.000 R@2, 1.000 MRR, 0.508 s p50, **$0.0580/1k — 35× cheaper**). Keep `cohere/rerank-4-fast` for dedicated `/rerank` endpoint simplicity or adopt `z-ai/glm-5.3-flash` low (listwise) if rerank volume makes the 68× savings material (test on full 60-candidate interactive lists before switching). Among decision models, `scaledown/classify` hit 1.000 R@2 but took 11.8 s p50; the other four hit 0.9167 R@2 / 1.000 MRR (`liquid/d1.3-ultra` at 0.996 s, $0.0303/1k).
- **4M-context unchunked submissions (96,306 chars × 2 passes):** Both **`subq/subq-snap-1.3`** (2/2 exact hits in **0.262 s p50**, 0 errors, $2.63/1k) and **`subq/subq-savant-1.5`** (2/2 exact hits in **3.432 s p50**, 0 errors, $5.47/1k) retrieved exact embedded facts without chunking. Use `subq/subq-snap-1.3` for huge unchunked yes/no/choice triage and `subq/subq-savant-1.5` when unchunked extraction over massive submissions is needed.

## ops_extract (45 sealed real post-Dec-25 POP messages × 2 passes; 22 gold spans)

| Model / setting | Kind | Precision (P1/P2) | Recall (P1/P2) | Empty-FP (P1/P2) | Non-verb | Avg pts | Errors | p50 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `scaledown/extract` | extract | **43.8% / 53.9%** | 31.8% / 31.8% | **3.2% / 2.4%** | 0 / 0 | **-0.36** | 0 | 20.256 | 0.0454 |
| `subq/subq-savant-1.5` (low, direct) | gen | 36.4% / 36.7% | 54.6% / 50.0% | 6.1% / 6.1% | 1 / 0 | -1.30 | 0 | 3.994 | 0.8478 |
| `anthropic/claude-haiku-5.5` (low) | gen | 45.7% / 40.0% | **95.5% / 90.9%** | 7.7% / 8.5% | 0 / 0 | -1.57 | 0 | 2.112 | 0.2156 |
| `z-ai/glm-5.3-flash` (low) | gen | 37.0% / 40.5% | 77.3% / 77.3% | 9.3% / 8.1% | 1 / 1 | -1.68 | 0 | 0.471 | 0.0708 |
| `meta/muse-ember-1.1` (low) | gen | 32.6% / 37.2% | 63.6% / 72.7% | 8.1% / 7.7% | 0 / 0 | -1.86 | 0 | 1.708 | 0.2864 |
| `anthropic/claude-haiku-5.5` (medium) | gen | 38.9% / 40.0% | **95.5% / 100.0%** | 9.7% / 9.7% | 0 / 0 | -2.02 | 0 | 2.401 | 0.2547 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | gen | 31.9% / 32.1% | 68.2% / 81.8% | 8.9% / 10.5% | 0 / 0 | -2.43 | 0 | 1.806 | 0.1528 |
| `openai/gpt-6-luna` (medium) | gen | 29.9% / 35.7% | 90.9% / 90.9% | 12.1% / 10.5% | 0 / 0 | -2.86 | 0 | 2.083 | 0.1295 |
| `openai/gpt-6-luna` (low) | gen | 30.2% / 29.2% | 86.4% / 86.4% | 12.1% / 12.5% | 1 / 1 | -3.23 | 0 | 1.974 | 0.1155 |
| `mistralai/mistral-5-nano` (low) | gen | 31.3% / 30.3% | 95.5% / 90.9% | 13.7% / 12.9% | 1 / 0 | -3.25 | 0 | 1.240 | 0.1422 |
| `tencent/hy4.1-flash` (off) | gen | 25.6% / 26.8% | 90.9% / 86.4% | 12.1% / 10.9% | 1 / 0 | -4.11 | 0 | 0.925 | 0.0481 |
| `mistralai/mistral-5-flash` (low) | gen | 27.8% / 25.3% | 90.9% / 90.9% | 12.9% / 13.7% | 0 / 0 | -4.14 | 0 | 1.683 | 0.2763 |

## ops_rerank (6 EN/zh-CN/SKU queries × 8 docs × 2 passes)

| Model / setting | Kind | Recall@2 | MRR | Errors | p50 (s) | p95 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `z-ai/glm-5.3-flash` (low) | gen | **1.000** | **1.000** | 0 | 0.330 | 0.520 | **0.0304** |
| `tencent/hy4.1-flash` (off) | gen | **1.000** | **1.000** | 0 | 1.706 | 2.593 | **0.0162** |
| `anthropic/claude-haiku-5.5` (low) | gen | **1.000** | **1.000** | 0 | 0.508 | 2.422 | 0.0580 |
| `scaledown/classify` | decision | **1.000** | **1.000** | 0 | 11.804 | 16.224 | 0.0566 |
| `amazon/rerank-v1` | cross-enc | **1.000** | **1.000** | 0 | 0.744 | 0.793 | 1.0000 |
| `cohere/rerank-4-fast` | cross-enc | **1.000** | **1.000** | 0 | **0.316** | 0.712 | 2.0667 |
| `cohere/rerank-4-pro` | cross-enc | **1.000** | **1.000** | 0 | **0.309** | 0.791 | 2.5625 |
| `openai/gpt-6-luna` (low) | gen | 0.958 | 1.000 | 0 | 2.291 | 3.061 | 0.0985 |
| `mistralai/mistral-5-nano` (low) | gen | 0.958 | 1.000 | 0 | 1.324 | 2.815 | 0.1042 |
| `openai/gpt-6-luna` (medium) | gen | 0.958 | 1.000 | 0 | 1.909 | 4.952 | 0.1190 |
| `anthropic/claude-haiku-5.5` (medium) | gen | 0.958 | 1.000 | 0 | 2.227 | 2.733 | 0.1211 |
| `liquid/d1.3-ultra` | decision | 0.917 | 1.000 | 0 | 0.996 | 1.347 | 0.0303 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | gen | 0.917 | 1.000 | 0 | 1.401 | 2.951 | 0.0792 |
| `google/gemini-decision-2` | decision | 0.917 | 1.000 | 0 | 2.077 | 2.253 | 0.1033 |
| `nace/drex-max-v2.5` | decision | 0.917 | 1.000 | 0 | 1.969 | 7.677 | 0.1119 |
| `mistralai/mistral-5-flash` (low) | gen | 0.917 | 1.000 | 0 | 1.427 | 2.841 | 0.1419 |
| `subq/subq-snap-1.3` | decision | 0.917 | 1.000 | 0 | 1.148 | 22.120 | 0.1676 |
| `subq/subq-savant-1.5` (low, direct) | gen | 0.917 | 1.000 | 0 | 2.925 | 5.751 | 0.3369 |
| `meta/muse-ember-1.1` (low) | gen | 0.833 | 0.833 | 2 | 2.060 | 2.974 | 0.2758 |

## 4M-context unchunked probe (96,306 chars × 2 passes)

| Model | Kind | Exact hits / 2 | Errors | p50 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- |
| `subq/subq-snap-1.3` (direct) | decision | **2 / 2** | 0 | **0.262** | 2.6266 |
| `subq/subq-savant-1.5` (low, direct) | gen | **2 / 2** | 0 | 3.432 | 5.4744 |

## Evidence archive

- `Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-full-slate-extract-rerank-4m.zip` · 3 files, SHA-256 starts `178dcc44df9235ac`.
- `Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-full-slate-savant-nace-supplement.zip` · 3 files, SHA-256 starts `35a715c6f1e8a609`.
