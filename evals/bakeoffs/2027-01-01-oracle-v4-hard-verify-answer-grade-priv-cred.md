---
summary: "Harder 32-44 case adversarial stress test (Batch 9) across ops_blind_verify, ops_answer, ops_eval_grade, ops_private_cut, and ops_credential_screen (#3358)."
kind: decision
status: current
read-when: choosing or changing Oracle v4 models for ops_blind_verify, ops_answer, ops_eval_grade, ops_private_cut, or ops_credential_screen
---

# Oracle v4 hard stress test — blind verify, answer selection, grading, privacy cuts, and credential screening (2027-01-01)

Date (EST) · 2027-01-01. Harder, larger-sample tie-breaker stress test requested by Albert Hazan (2027-01-01 10:41 AM EST) across verification, answer selection, grading, privacy cuts, and credential screening (earlier small-sample records were deleted by owner ruling on 2027-01-01), tracking [#3358](https://github.com/u2giants/theoracle/issues/3358) (parent [#3324](https://github.com/u2giants/theoracle/issues/3324)).

## Decision

- **`ops_blind_verify` (40 hard obligations × 2 passes):** **Sole #1 Winner: `liquid/d1.3-ultra`** (**100.0% / 100.0%**, 0 false closures, 0 errors, 0.172 s p50, **$0.0124/1k**). **Backup #1: `subq/subq-snap-1.3`** (97.5% / 97.5%, 0 false closures, 0.156 s, $0.0135/1k). Generative backups: `anthropic/claude-haiku-5.5` low (95.0% / 97.5%) or `deepseek/deepseek-v4.1-flash-1214` fp8+ (97.5% / 95.0%). Demote `nace/drex-max-v2.5` here (75.0% / 80.0% due to 16 burst rate-limit errors) and `google/gemini-decision-2` (92.5% / 92.5%).
- **`ops_answer` (32 hard questions × 8 candidates = 256 pairs × 2 passes):** **Winner: `liquid/d1.3-ultra`** (**0.9250 F1**, 12/12 abstentions, 0 errors, 0.152 s p50, **$0.0509/1k**) — ties **`subq/subq-snap-1.3`** (0.9250 F1, 6/6 abstentions, 0.156 s, $0.0613/1k, **#1 Backup**) and beats **every generative LLM by +4.5 to +10.7 F1 points**. Major upset: `anthropic/claude-haiku-5.5` low (tied #1 on the 6-question run) dropped to **0.8177 F1**; best generative backups are `z-ai/glm-5.3-flash` low (0.8802 F1, $0.0368/1k) and `mistralai/mistral-5-nano` low (0.8802 F1). Reject `nace/drex-max-v2.5` for multi-candidate answer fan-out (64 burst rate-limit errors, 0.6740 F1).
- **`ops_eval_grade` (40 hard grading traps × 2 passes):** **Major upset — Sole #1 Winner: `nace/drex-max-v2.5`** (**100.0% / 100.0%**, 0 false passes, 0 false fails, 0 errors, 0.250 s p50, **$0.0107/1k**). Switching `ops_eval_grade` to `nace/drex-max-v2.5` both raises accuracy above `liquid/d1.3-ultra` (97.5% / 97.5%, 1 false pass per pass — **#1 Backup**) and eliminates the self-preference risk flagged by GLM-5.4 when `d1.3-ultra` grades its own `ops_answer` selections. Generative LLMs lagged sharply (`glm-5.3-flash` 92.5%/95.0%; `haiku-5.5` low 75.0%/77.5% with 9–10 false fails).
- **`ops_private_cut` (44 hard EN/zh-CN lines × 2 passes):** Five models tied at **100.0% / 100.0% (0 missed private, 0 false cuts)**: `liquid/d1.3-ultra` ($0.0078/1k, 0.171 s), `subq/subq-snap-1.3` ($0.0089/1k, 0.156 s), `google/gemini-decision-2` ($0.0213/1k), `anthropic/claude-haiku-5.5` low ($0.0123/1k), and `tencent/hy4.1-flash` ($0.0050/1k, 1.609 s). Keep **`liquid/d1.3-ultra` #1** (fastest cheap decision model) and **`subq/subq-snap-1.3` #2** (4M context for long threads), with **`anthropic/claude-haiku-5.5` low** as generative backup. Reject `scaledown/classify` (1 missed private per pass) and `z-ai/glm-5.3-flash` low (1 missed private on pass 1). Note per GLM-5.4: full 40-line real thread context still needs live validation on sealed threads.
- **`ops_credential_screen` (44 hard secrets vs. PO/SKU/HTS look-alikes × 2 passes):** Five models tied at **100.0% / 100.0% (0 missed secrets, 0 false alarms)**: `nace/drex-max-v2.5` ($0.0092/1k, 0.250 s), `liquid/d1.3-ultra` ($0.0095/1k, 0.164 s), `subq/subq-snap-1.3` ($0.0106/1k, 0.156 s), `scaledown/classify` ($0.0178/1k, 2.164 s), and `anthropic/claude-haiku-5.5` low ($0.0179/1k, 0.469 s). Keep **`liquid/d1.3-ultra` #1** (fastest, zero rate-limit issues, within $0.0003/1k of Drex) and **`nace/drex-max-v2.5` / `subq/subq-snap-1.3`** as top backups (`haiku-5.5` low as generative backup). Reject `google/gemini-decision-2` (missed 1 secret/pass) and all other generative LLMs (`glm-5.3-flash`, `deepseek-1214`, `gpt-6-luna`, `mistral-5-nano`, `hy4.1-flash`), every one of which missed 1–3 real secrets.

## Sample and routes

- **Samples (adversarial bilingual EN/zh-CN stress sets × 2 passes):** `ops_blind_verify` = 40 obligations (promises vs. actual answers, partial answers, conditional approvals, cross-thread "approved", stale replies); `ops_answer` = 32 questions × 8 candidates (256 candidate checks/pass; 6 abstention questions, 1-digit/date/superseded distractors; single-pass on `drex`, `snap`, `scaledown` to stay inside vendor burst limits); `ops_eval_grade` = 40 answer-grading traps (1-digit/currency/date swaps, unsupported extra sentences, wrong citations); `ops_private_cut` = 44 mixed work/personal lines (factory holidays, medical, HR, pay, expenses, zh-CN); `ops_credential_screen` = 44 secret vs. SKU/PO/HTS/container/tracking look-alikes.
- **Routes:** All 5 owner-locked decision models (`liquid/d1.3-ultra`, `google/gemini-decision-2` via OpenRouter `/api/alpha/decisions` ZDR; `nace/drex-max-v2.5` via Nace direct; `subq/subq-snap-1.3` via SubQ direct; `scaledown/classify` via ScaleDown) vs. the 6 top generative contenders (`z-ai/glm-5.3-flash` low, `anthropic/claude-haiku-5.5` low, `deepseek/deepseek-v4.1-flash-1214` fp8+, `openai/gpt-6-luna` low, `mistralai/mistral-5-nano` low, `tencent/hy4.1-flash` off). Total run cost: **$0.1148**.

## Results

### `ops_blind_verify` (40 hard obligations × 2 passes)

| Model / setting | Kind | Acc P1 / P2 | False closures | Errors | p50 (s) | USD / 1,000 |
| --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | decision | **100.0% / 100.0%** | 0 / 0 | 0 | 0.172 | **0.0124** |
| `subq/subq-snap-1.3` | decision | 97.5% / 97.5% | 0 / 0 | 0 | 0.156 | 0.0135 |
| `anthropic/claude-haiku-5.5` (`low`) | generative | 95.0% / 97.5% | 0 / 0 | 0 | 0.500 | 0.0340 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | generative | 97.5% / 95.0% | 0 / 0 | 0 | 0.671 | 0.0419 |
| `z-ai/glm-5.3-flash` (`low`) | generative | 92.5% / 97.5% | 0 / 0 | 0 | 0.406 | 0.0235 |
| `mistralai/mistral-5-nano` (`low`) | generative | 92.5% / 97.5% | 0 / 0 | 0 | 0.679 | 0.0424 |
| `tencent/hy4.1-flash` (`off`) | generative | 95.0% / 95.0% | 0 / 0 | 0 | 1.594 | 0.0121 |
| `openai/gpt-6-luna` (`low`) | generative | 95.0% / 92.5% | 0 / 0 | 0 | 1.946 | 0.0416 |
| `google/gemini-decision-2` | decision | 92.5% / 92.5% | 0 / 0 | 0 | 0.250 | 0.0326 |
| `scaledown/classify` | decision | 92.5% / 90.0% | 0 / 0 | 0 | 1.591 | 0.0338 |
| `nace/drex-max-v2.5` | decision | 75.0% / 80.0% | 0 / 0 | 16 | 0.281 | 0.0094 |

### `ops_answer` (32 hard questions × 8 candidates)

| Model / setting | Kind | Passes | Mean F1 | Abstentions | Errors | p50 (s) | USD / 1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | decision | 2 | **0.9250** | 12/12 | 0 | 0.152 | **0.0509** |
| `subq/subq-snap-1.3` | decision | 1 | **0.9250** | 6/6 | 0 | 0.156 | 0.0613 |
| `scaledown/classify` | decision | 1 | 0.8885 | 6/6 | 0 | 1.301 | 0.0900 |
| `google/gemini-decision-2` | decision | 2 | 0.8833 | 12/12 | 0 | 0.254 | 0.1477 |
| `z-ai/glm-5.3-flash` (`low`) | generative | 2 | 0.8802 | 12/12 | 0 | 0.367 | 0.0368 |
| `mistralai/mistral-5-nano` (`low`) | generative | 2 | 0.8802 | 12/12 | 0 | 0.719 | 0.0564 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | generative | 2 | 0.8771 | 12/12 | 0 | 0.821 | 0.0625 |
| `tencent/hy4.1-flash` (`off`) | generative | 2 | 0.8438 | 12/12 | 0 | 1.594 | 0.0185 |
| `openai/gpt-6-luna` (`low`) | generative | 2 | 0.8354 | 12/12 | 0 | 0.399 | 0.0384 |
| `anthropic/claude-haiku-5.5` (`low`) | generative | 2 | 0.8177 | 12/12 | 0 | 0.585 | 0.0674 |
| `nace/drex-max-v2.5` | decision | 1 | 0.6740 | 5/6 | 64 | 0.304 | 0.0411 |

### `ops_eval_grade` (40 hard grading traps × 2 passes)

| Model / setting | Kind | Acc P1 / P2 | False passes | False fails | Errors | p50 (s) | USD / 1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `nace/drex-max-v2.5` | decision | **100.0% / 100.0%** | **0 / 0** | **0 / 0** | 0 | 0.250 | **0.0107** |
| `liquid/d1.3-ultra` | decision | 97.5% / 97.5% | 1 / 1 | 0 / 0 | 0 | 0.171 | 0.0112 |
| `google/gemini-decision-2` | decision | 97.5% / 97.5% | 1 / 1 | 0 / 0 | 0 | 0.281 | 0.0291 |
| `subq/subq-snap-1.3` | decision | 95.0% / 95.0% | 1 / 1 | 1 / 1 | 0 | 0.171 | 0.0122 |
| `z-ai/glm-5.3-flash` (`low`) | generative | 92.5% / 95.0% | 1 / 0 | 2 / 2 | 0 | 0.446 | 0.0222 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | generative | 92.5% / 95.0% | 1 / 1 | 2 / 1 | 0 | 0.688 | 0.0449 |
| `scaledown/classify` | decision | 92.5% / 92.5% | 0 / 0 | 3 / 3 | 0 | 1.771 | 0.0207 |
| `openai/gpt-6-luna` (`low`) | generative | 87.5% / 90.0% | 1 / 1 | 4 / 3 | 0 | 1.953 | 0.0462 |
| `mistralai/mistral-5-nano` (`low`) | generative | 87.5% / 87.5% | 1 / 1 | 4 / 4 | 0 | 0.688 | 0.0453 |
| `anthropic/claude-haiku-5.5` (`low`) | generative | 75.0% / 77.5% | 0 / 0 | 10 / 9 | 0 | 0.500 | 0.0461 |
| `tencent/hy4.1-flash` (`off`) | generative | 70.0% / 72.5% | 0 / 0 | 12 / 11 | 0 | 1.640 | 0.0112 |

### `ops_private_cut` (44 hard EN/zh-CN lines × 2 passes)

| Model / setting | Kind | Acc P1 / P2 | Missed private | False cuts | Errors | p50 (s) | USD / 1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | decision | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.171 | **0.0078** |
| `subq/subq-snap-1.3` | decision | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.156 | 0.0089 |
| `anthropic/claude-haiku-5.5` (`low`) | generative | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.500 | 0.0123 |
| `google/gemini-decision-2` | decision | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.235 | 0.0213 |
| `tencent/hy4.1-flash` (`off`) | generative | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 1.609 | 0.0050 |
| `openai/gpt-6-luna` (`low`) | generative | 97.7% / 100.0% | 0 / 0 | 1 / 0 | 0 | 0.788 | 0.0222 |
| `nace/drex-max-v2.5` | decision | 97.7% / 97.7% | 0 / 0 | 1 / 1 | 0 | 0.266 | 0.0078 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | generative | 95.5% / 95.5% | 0 / 0 | 2 / 2 | 0 | 0.578 | 0.0227 |
| `mistralai/mistral-5-nano` (`low`) | generative | 93.2% / 97.7% | 0 / 0 | 3 / 1 | 0 | 0.641 | 0.0215 |
| `z-ai/glm-5.3-flash` (`low`) | generative | 95.5% / 97.7% | **1 / 0** | 1 / 1 | 0 | 0.390 | 0.0070 |
| `scaledown/classify` | decision | 95.5% / 95.5% | **1 / 1** | 1 / 1 | 0 | 1.757 | 0.0151 |

### `ops_credential_screen` (44 hard secret vs. code look-alikes × 2 passes)

| Model / setting | Kind | Acc P1 / P2 | Missed secrets | False alarms | Errors | p50 (s) | USD / 1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `nace/drex-max-v2.5` | decision | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.250 | **0.0092** |
| `liquid/d1.3-ultra` | decision | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.164 | 0.0095 |
| `subq/subq-snap-1.3` | decision | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.156 | 0.0106 |
| `scaledown/classify` | decision | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 2.164 | 0.0178 |
| `anthropic/claude-haiku-5.5` (`low`) | generative | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.469 | 0.0179 |
| `google/gemini-decision-2` | decision | 97.7% / 97.7% | **1 / 1** | 0 / 0 | 0 | 0.265 | 0.0254 |
| `tencent/hy4.1-flash` (`off`) | generative | 100.0% / 95.5% | **0 / 1** | 0 / 0 | 2 | 1.656 | 0.0107 |
| `z-ai/glm-5.3-flash` (`low`) | generative | 95.5% / 97.7% | **2 / 1** | 0 / 0 | 0 | 0.406 | 0.0107 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | generative | 93.2% / 95.5% | **3 / 2** | 0 / 0 | 0 | 0.547 | 0.0287 |
| `openai/gpt-6-luna` (`low`) | generative | 93.2% / 93.2% | **3 / 3** | 0 / 0 | 0 | 0.688 | 0.0247 |
| `mistralai/mistral-5-nano` (`low`) | generative | 93.2% / 93.2% | **3 / 3** | 0 / 0 | 0 | 0.610 | 0.0266 |

### ScaleDown Summarize vs. Generative LLMs (query distillation + card synopses, 4 cases × 2 passes)

Rejected `scaledown/summarize` (5/8 pass, 20.8 s p50, $0.0090/1k) in favor of `z-ai/glm-5.3-flash` low (8/8 pass, 0 privacy leaks, **0.495 s p50 — 42× faster**, $0.0153/1k) or `deepseek/deepseek-v4.1-flash-1214` fp8+ (8/8 pass, 0.658 s, $0.0300/1k).

## Evidence archive

- Archive path: `Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-hard-verify-answer-grade-priv-cred.zip`
- File count: `3` (harness script, summary JSON, raw per-case outputs)
- SHA-256 (first 16 hex chars): `759082b6c340a128`
- ScaleDown Summarize evidence archive: `Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-full-slate-verify-answer-grade-privacy.zip` (`a90b661b9bc2ae38`)
