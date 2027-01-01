---
summary: "Difficult-vision bake-off on POP's real 14-lane licensed workflow diagram across all 7 owner-locked configs (Sonnet 5.6 low wins 22/22; Step-5 drops to 50-55%)."
kind: decision
status: current
read-when: choosing or verifying an Oracle v4 difficult-vision (complex swimlane diagram) model
---

# Oracle v4 difficult vision on real 14-lane swimlane diagram (2027-01-01)

Date (EST) · 2027-01-01. Follow-up difficult-vision bake-off requested by Albert using POP's real 14-swimlane licensed workflow diagram (replacing the toy 4-lane synthetic diagrams in [2027-01-01-oracle-v4-full-slate-vision-embeddings.md](2027-01-01-oracle-v4-full-slate-vision-embeddings.md), which did not separate models). Parent issue [#3324](https://github.com/u2giants/theoracle/issues/3324), child [#3358](https://github.com/u2giants/theoracle/issues/3358).

## Decision

- **Replace `stepfun/step-5` on `ops_vision_diagram` immediately.** On the real 14-lane workflow diagram, `stepfun/step-5` low collapsed to **50.0% / 54.5%** (11/22 and 12/22), repeatedly shifting box ownership by 1–2 swimlanes.
- **Primary winner (`ops_vision_diagram`):** **`anthropic/claude-sonnet-5.6` (low, OpenRouter ZDR)** — the only model to score **100.0% / 100.0%** (22/22 on both passes), with 0 errors and fast **6.96 s p50** latency ($19.33 per 1,000 diagrams).
- **Backup / low-cost primary option:** **Straitly `gemini-3.8-flash` (medium)** scored **95.5% / 95.5%** (21/22 on both passes, 13.8 s p50, **$2.92 per 1,000 — 6.6× cheaper than Sonnet 5.6**) and **Straitly `gemini-3.8-flash` (high)** scored **100.0% / 95.5%** (22/22 and 21/22, 51.4 s p50, **$4.59 per 1,000 — 4.2× cheaper than Sonnet 5.6**). Both missed only a single subtle 1-pixel cross-lane arrow continuation on 1–2 passes.
- **Rejected:** `stepfun/step-5` low (50.0% / 54.5%), `qwen/qwen3.5-397b-a17b` (0% at 4k cap; 63.6% / 63.6% at 16k cap with reasoning off), and `qwen/qwen3.8-max-0902` (0% at 4k cap due to mandatory reasoning; 90.9% / 100.0% at 16k cap at 58.5 s p50 and $38.65/1k; OpenRouter `:batch` job failed asynchronously).

## Sample, routes, and settings

- **Sample:** POP's real 14-swimlane licensed workflow diagram (original 6359×7610 PNG resized cleanly with Lanczos to 2340×2800 lossless PNG, 581 KB, archived privately in Dropbox). Scored against **22 verified ground-truth checks** spanning diagram metadata, swimlane count and boundaries, swimlane box ownership, multi-lane solid and dashed arrow tracing, conditional split targets, and system-of-record lists × **2 passes**.
- **Routes & pricing:** `anthropic/claude-sonnet-5.6`, `stepfun/step-5`, `qwen/qwen3.8-max-0902`, and `qwen/qwen3.5-397b-a17b` via OpenRouter (`data_collection="deny"`); `gemini-3.8-flash` low/medium/high via Straitly direct (`https://api.straitly.ai/v1/chat/completions`, verified catalog rate $0.60/M input, $3.00/M output). Initial run used uniform `max_tokens=4096`; a fairness retry re-ran both Qwen models at `max_tokens=16384` so internal reasoning tokens could not truncate JSON output.

## Results (22 verified checks × 2 passes)

| Model / route / effort | Token cap | Hits (P1 / P2) | Acc (P1 / P2) | Errors | p50 (s) | p95 (s) | USD/1,000 | Notes |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `anthropic/claude-sonnet-5.6` (OpenRouter ZDR, low) | 4,096 | **22/22 / 22/22** | **100.0% / 100.0%** | 0 | **6.96** | 7.46 | 19.3347 | **Winner** (perfect, fast) |
| `gemini-3.8-flash` (Straitly, high) | 4,096 | **22/22** / 21/22 | **100.0%** / 95.5% | 0 | 51.40 | 101.10 | 4.5918 | **Backup #1** (4.2× cheaper) |
| `gemini-3.8-flash` (Straitly, medium) | 4,096 | 21/22 / 21/22 | 95.5% / 95.5% | 0 | 13.80 | 25.68 | **2.9222** | **Backup #2** (6.6× cheaper) |
| `gemini-3.8-flash` (Straitly, low) | 4,096 | 21/22 / 21/22 | 95.5% / 95.5% | 0 | 28.79 | 34.10 | 6.1334 | Slower & pricier than med |
| `qwen/qwen3.8-max-0902` (OpenRouter sync, low) | 16,384 | 20/22 / **22/22** | 90.9% / **100.0%** | 0 | 58.52 | 88.88 | 38.6476 | 0/22 at 4k cap; `:batch` failed |
| `qwen/qwen3.5-397b-a17b` (OpenRouter, off) | 16,384 | 14/22 / 14/22 | 63.6% / 63.6% | 0 | 17.67 | 17.81 | 2.4832 | 0/22 at 4k cap (low); lane shifts |
| `stepfun/step-5` (OpenRouter, low) | 4,096 | 11/22 / 12/22 | 50.0% / 54.5% | 0 | 4.98 | 7.16 | 4.6745 | **Rejected** (shifted lanes) |
| `qwen/qwen3.8-max-0902:batch` (OpenRouter Batch) | 4,096 | — | — | 2 | — | — | — | Batch job `status=failed` |

## Evidence archive

- `Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-gina-14lane-swimlane-vision.zip` · 3 files, SHA-256 starts `1577dc179480dda3`.
- `Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-gina-qwen-16k-retry.zip` · 3 files, SHA-256 starts `fe5af3b9d6a41c7a`.
