---
summary: "Stage 7B.2 ops_extract (#3109 45 sealed real POP messages) and 4M-context unchunked probes (SubQ Snap 1.3 & Savant 1.5)."
kind: decision
status: current
read-when: choosing an Oracle v4 extraction model (ops_extract) or a 4M-context unchunked submission model
---

# Oracle v4 extraction (#3109) and 4M-context unchunked probes (2027-01-01)

Date (EST) · 2027-01-01. Stage 7B.2 full-slate evaluation of `ops_extract` (`#3109` §2a, 45 sealed real post-Dec-25 POP messages) and 4M-context unchunked probes (`#3358`, parent `#3324`). Earlier small-sample reranking runs were deleted by owner ruling (2027-01-01 4:12 PM EST); production-scale 60→12 reranking lives in [2027-01-01-oracle-v4-rerank-60to12-and-embed-cutoff.md](2027-01-01-oracle-v4-rerank-60to12-and-embed-cutoff.md).

## Decision

- **`ops_extract` (`#3109` §2a, 45 sealed real post-Dec-25 POP messages × 2 passes): UNSETTLED — hold switch.** **No model passed the 4-gate `#3109` bar** (`>=80%` precision, `>=70%` recall, `F1 >= 0.65` on request/wait/end, `<=5%` empty-FP), and per the GLM-5.4 + GPT-6.3 Astra Low audits the 45-message key requires human adjudication and expansion to 160 real messages before locking a winner. Keep Stage 8.1 locked to Arm C + forward-only obligation tracking (zero bulk historical LLM extraction). **`scaledown/extract`** scored best on points (**-0.36**, precision 43.8%/53.9%, **only model under the 5% empty-FP gate** at 3.2%/2.4%, 0 non-verbatim errors, $0.0454/1k) though low recall (31.8%) and slow (20.3 s p50); among generative LLMs, `anthropic/claude-haiku-5.5` low had the best recall/F1 balance (95.5%/90.9% recall, 45.7%/40.0% precision, -1.57 pts) and `subq/subq-savant-1.5` low led generative points (-1.30 pts; replaces non-slate `levanto/sage2` as backup in POP Admin).
- **4M-context unchunked submissions (96,306 chars × 2 passes):** Both **`subq/subq-snap-1.3`** (2/2 exact hits in **0.262 s p50**, 0 errors, $2.63/1k) and **`subq/subq-savant-1.5`** (2/2 exact hits in **3.432 s p50**, 0 errors, $5.47/1k) retrieved exact embedded facts without chunking.

## `ops_extract` (45 sealed real post-Dec-25 POP messages × 2 passes; 22 gold spans)

| Model / setting | Kind | Precision (P1/P2) | Recall (P1/P2) | Empty-FP (P1/P2) | Non-verb | Avg pts | Errors | p50 (s) | USD / 1,000 |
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

## 4M-context unchunked probes (96,306 chars × 2 passes)

| Model / route | Exact hits | Errors | p50 (s) | USD / 1,000 |
| --- | --- | --- | --- | --- |
| `subq/subq-snap-1.3` (SubQ direct `/v1/systemone`) | **2 / 2** | 0 | **0.262** | 2.63 |
| `subq/subq-savant-1.5` (SubQ direct, low) | **2 / 2** | 0 | 3.432 | 5.47 |

## Evidence archive

- `Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-full-slate-extract-rerank-4m.zip` · 3 files, SHA-256 starts `4fa7e43e33c61156`.
- `Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-full-slate-savant-nace-supplement.zip` · 3 files, SHA-256 starts `35a715c6f1e8a609`.
