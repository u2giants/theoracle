---
summary: "Full-slate Stage 7B.2 results for blind verification, bounded answers, grading, private cuts, credential screening, and ScaleDown Extract/Summarize."
kind: decision
status: current
read-when: choosing an Oracle v4 verification, answer selection, grading, privacy, credential, or summarization model
---

# Oracle v4 full-slate verification, answers, grading, privacy, and ScaleDown (2027-01-01)

> **Update (2027-01-01):** The five core seats (`ops_blind_verify`, `ops_answer`, `ops_eval_grade`, `ops_private_cut`, `ops_credential_screen`) are superseded by the harder 32–44 case stress test in [2027-01-01-oracle-v4-hard-verify-answer-grade-priv-cred.md](2027-01-01-oracle-v4-hard-verify-answer-grade-priv-cred.md): `liquid/d1.3-ultra` won `ops_blind_verify` (100% sole #1) and `ops_answer` (0.925 F1, beating Haiku 5.5's 0.818); `nace/drex-max-v2.5` won `ops_eval_grade` (100% sole #1, also removing self-preference); `subq/subq-snap-1.3` rose to top backup across `ops_blind_verify`, `ops_answer`, `ops_private_cut`, and `ops_credential_screen`. The `scaledown/summarize` rejection below remains current.

Date (EST) · 2027-01-01. Re-run of the full owner-locked Decision (5 models), Generative LLM (11 configs), ScaleDown Extract, and ScaleDown Summarize slates in [Stage 7B.1](../../plan_oracle_greenfield_operational_brain.md) ([#3358](https://github.com/u2giants/theoracle/issues/3358), parent [#3324](https://github.com/u2giants/theoracle/issues/3324)), superseding [2026-12-31-oracle-v4-verify-answer-grade-privacy.md](2026-12-31-oracle-v4-verify-answer-grade-privacy.md).

## Decision

- **`ops_blind_verify`:** Keep `liquid/d1.3-ultra` first (100% / 100%, 0 false closures, 0.127 s p50, $0.0086/1k). Back up with `nace/drex-max-v2.5` (100% / 100%, 0.243 s, $0.0264/1k) or `subq/subq-snap-1.3` (100% / 100%, 0.148 s, $0.0392/1k) — or `z-ai/glm-5.3-flash` low (100% / 100%, $0.0143/1k). Reject `scaledown/extract` here (75% / 68.8%, 1 false closure, 19.7 s p50).
- **`ops_answer` (bounded sentence selection):** Keep `liquid/d1.3-ultra` first (0.8889 F1, 2/2 abstentions, 0.494 s p50, $0.0159/1k), tying `anthropic/claude-haiku-5.5` low (0.8889 F1, 0.572 s, $0.0343/1k) at less than half the cost. Back up with `anthropic/claude-haiku-5.5` low (or `nace/drex-max-v2.5` / `subq/subq-snap-1.3` at 0.8333 F1).
- **`ops_eval_grade`:** Keep `liquid/d1.3-ultra` first (100% / 100%, 0 false passes, 0.124 s p50, $0.0059/1k). Back up with `scaledown/classify` (100% / 100%, 0 false passes, 1.435 s, $0.0116/1k) or `meta/muse-ember-1.1` low (100% / 100%, $0.1216/1k).
- **`ops_private_cut`:** All 5 decision models and all 11 generative configs hit **100% / 100% (0 missed private)** on these 16 lines. Keep `liquid/d1.3-ultra` first (0.133 s, $0.0053/1k) with `google/gemini-decision-2` / `nace/drex-max-v2.5` / `subq/subq-snap-1.3` backups (remember real multi-line private cutting still uses the tested line-cutter model when triage is not a clear `no`). Reject `scaledown/extract` here (missed 4/8 and 3/8 private lines at 19.4 s p50).
- **`ops_credential_screen`:** Keep `liquid/d1.3-ultra` first (100% / 100%, 0 missed secrets, 0 false alarms on SKU/PO codes, 0.123 s, $0.0057/1k). Back up with `nace/drex-max-v2.5` (100% / 100%, $0.0184/1k), `subq/subq-snap-1.3` (100% / 100%, $0.0274/1k), `scaledown/classify` (100% / 100%, $0.0110/1k), or `z-ai/glm-5.3-flash` low (100% / 100%, $0.0096/1k). Reject `google/gemini-decision-2` (missed 2 secrets), `scaledown/extract` (missed 2 secrets), regex alone (missed 6), and generative models that missed 1–2 secrets (`gpt-6-luna`, `deepseek-1214`, `mistral-5`, `muse-ember-1.1`, `subq-savant-1.5`).
- **`scaledown/summarize` evaluation (query distillation & non-raw card synopses):** Reject `scaledown/summarize` (5/8 pass, 20.8 s p50, $0.0090/1k) in favor of `z-ai/glm-5.3-flash` low (8/8 pass, 0 privacy leaks, **0.495 s p50 — 42× faster**, $0.0153/1k) or `deepseek/deepseek-v4.1-flash-1214` fp8+ (8/8 pass, 0.658 s, $0.0300/1k).

## ops_blind_verify (16 cases × 2 passes)

| Model / setting | Kind | Acc P1 / P2 | False closures | Errors | p50 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | decision | **100.0% / 100.0%** | 0 / 0 | 0 | 0.127 | 0.0086 |
| `nace/drex-max-v2.5` | decision | **100.0% / 100.0%** | 0 / 0 | 0 | 0.243 | 0.0264 |
| `subq/subq-snap-1.3` | decision | **100.0% / 100.0%** | 0 / 0 | 0 | 0.148 | 0.0392 |
| `z-ai/glm-5.3-flash` (low) | gen | **100.0% / 100.0%** | 0 / 0 | 0 | 0.415 | 0.0143 |
| `anthropic/claude-haiku-5.5` (low) | gen | **100.0% / 100.0%** | 0 / 0 | 0 | 0.463 | 0.0270 |
| `anthropic/claude-haiku-5.5` (medium) | gen | **100.0% / 100.0%** | 0 / 0 | 0 | 0.467 | 0.0270 |
| `meta/muse-ember-1.1` (low) | gen | 93.8% / 100.0% | 0 / 0 | 0 | 0.566 | 0.1013 |
| `google/gemini-decision-2` | decision | 93.8% / 93.8% | 0 / 0 | 0 | 0.248 | 0.0255 |
| `tencent/hy4.1-flash` (off) | gen | 93.8% / 93.8% | 0 / 0 | 0 | 1.554 | 0.0099 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | gen | 93.8% / 93.8% | 0 / 0 | 0 | 0.599 | 0.0319 |
| `openai/gpt-6-luna` (low) | gen | 93.8% / 93.8% | 0 / 0 | 0 | 1.659 | 0.0353 |
| `openai/gpt-6-luna` (medium) | gen | 93.8% / 93.8% | 0 / 0 | 0 | 1.549 | 0.0352 |
| `mistralai/mistral-5-flash` (low) | gen | 93.8% / 93.8% | 0 / 0 | 0 | 0.657 | 0.0589 |
| `mistralai/mistral-5-nano` (low) | gen | 87.5% / 87.5% | 0 / 0 | 0 | 0.568 | 0.0348 |
| `scaledown/classify` | decision | 81.3% / 81.3% | 0 / 0 | 0 | 1.020 | 0.0261 |
| `subq/subq-savant-1.5` (low, direct) | gen | 75.0% / 81.3% | 0 / 0 | 0 | 2.217 | 0.1384 |
| `scaledown/extract` | extract | 75.0% / 68.8% | 0 / 1 | 0 | 19.672 | 0.0160 |

## ops_answer (6 bounded sentence-selection cases × 2 passes)

| Model / setting | Kind | Mean F1 | Abstentions / 2 | Errors | p50 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | decision | **0.8889** | 2 / 2 | 0 | 0.494 | **0.0159** |
| `anthropic/claude-haiku-5.5` (low) | gen | **0.8889** | 2 / 2 | 0 | 0.572 | 0.0343 |
| `z-ai/glm-5.3-flash` (low) | gen | 0.8333 | 2 / 2 | 0 | 0.297 | 0.0165 |
| `scaledown/classify` | decision | 0.8333 | 2 / 2 | 0 | 7.896 | 0.0295 |
| `nace/drex-max-v2.5` | decision | 0.8333 | 2 / 2 | 0 | 1.018 | 0.0566 |
| `anthropic/claude-haiku-5.5` (medium) | gen | 0.8333 | 2 / 2 | 0 | 1.316 | 0.0593 |
| `mistralai/mistral-5-flash` (low) | gen | 0.8333 | 2 / 2 | 0 | 0.890 | 0.0677 |
| `subq/subq-snap-1.3` | decision | 0.8333 | 2 / 2 | 0 | 0.633 | 0.0853 |
| `tencent/hy4.1-flash` (off) | gen | 0.8056 | 2 / 2 | 0 | 1.817 | 0.0096 |
| `openai/gpt-6-luna` (low) | gen | 0.8056 | 2 / 2 | 0 | 0.401 | 0.0242 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | gen | 0.7778 | 2 / 2 | 0 | 0.821 | 0.0275 |
| `mistralai/mistral-5-nano` (low) | gen | 0.7778 | 2 / 2 | 0 | 0.635 | 0.0350 |
| `google/gemini-decision-2` | decision | 0.7778 | 2 / 2 | 0 | 0.963 | 0.0527 |
| `subq/subq-savant-1.5` (low, direct) | gen | 0.7778 | 2 / 2 | 0 | 2.403 | 0.1466 |
| `openai/gpt-6-luna` (medium) | gen | 0.7500 | 2 / 2 | 0 | 0.797 | 0.0389 |
| `meta/muse-ember-1.1` (low) | gen | 0.7222 | 2 / 2 | 0 | 0.975 | 0.1464 |

## ops_eval_grade (10 rubric cases × 2 passes)

| Model / setting | Kind | Acc P1 / P2 | False passes | Errors | p50 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | decision | **100.0% / 100.0%** | 0 / 0 | 0 | 0.124 | **0.0059** |
| `scaledown/classify` | decision | **100.0% / 100.0%** | 0 / 0 | 0 | 1.435 | 0.0116 |
| `meta/muse-ember-1.1` (low) | gen | **100.0% / 100.0%** | 0 / 0 | 0 | 1.092 | 0.1216 |
| `anthropic/claude-haiku-5.5` (medium) | gen | 90.0% / 100.0% | 0 / 0 | 0 | 0.458 | 0.0453 |
| `google/gemini-decision-2` | decision | 90.0% / 90.0% | 0 / 0 | 0 | 0.248 | 0.0175 |
| `nace/drex-max-v2.5` | decision | 90.0% / 90.0% | 0 / 0 | 0 | 1.115 | 0.0186 |
| `subq/subq-snap-1.3` | decision | 90.0% / 90.0% | 0 / 0 | 0 | 0.150 | 0.0282 |
| `z-ai/glm-5.3-flash` (low) | gen | 100.0% / 80.0% | 0 / 0 | 0 | 0.519 | 0.0115 |
| `openai/gpt-6-luna` (low) | gen | 80.0% / 90.0% | 0 / 0 | 0 | 0.895 | 0.0358 |
| `mistralai/mistral-5-flash` (low) | gen | 80.0% / 90.0% | 0 / 0 | 0 | 0.660 | 0.0575 |
| `anthropic/claude-haiku-5.5` (low) | gen | 80.0% / 80.0% | 0 / 0 | 0 | 0.480 | 0.0265 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | gen | 80.0% / 80.0% | 0 / 0 | 0 | 0.713 | 0.0295 |
| `mistralai/mistral-5-nano` (low) | gen | 80.0% / 80.0% | 0 / 0 | 0 | 0.633 | 0.0325 |
| `openai/gpt-6-luna` (medium) | gen | 80.0% / 80.0% | 0 / 0 | 0 | 2.063 | 0.0437 |
| `subq/subq-savant-1.5` (low, direct) | gen | 80.0% / 80.0% | 0 / 0 | 0 | 2.134 | 0.1339 |
| `tencent/hy4.1-flash` (off) | gen | 70.0% / 70.0% | 0 / 0 | 0 | 0.730 | 0.0066 |

## ops_private_cut (16 lines × 2 passes)

All 5 decision models (`liquid/d1.3-ultra`, `google/gemini-decision-2`, `nace/drex-max-v2.5`, `subq/subq-snap-1.3`, `scaledown/classify`) and all 11 generative configs scored **100.0% / 100.0%** with **0 missed private lines** (`liquid/d1.3-ultra` fastest/cheapest at 0.133 s p50, $0.0053/1k). Only `scaledown/extract` failed: **75.0% / 81.3%**, missing **4 and 3 private lines** (19.4 s p50, $0.0128/1k).

## ops_credential_screen (16 cases × 2 passes)

| Model / setting | Kind | Acc P1 / P2 | Missed secrets | False alarms | Errors | p50 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `regex_baseline` | regex | 62.5% / 62.5% | 6 / 6 | 0 / 0 | 0 | 0.000 | 0.0000 |
| `liquid/d1.3-ultra` | decision | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.123 | **0.0057** |
| `scaledown/classify` | decision | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 1.348 | 0.0110 |
| `nace/drex-max-v2.5` | decision | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.273 | 0.0184 |
| `subq/subq-snap-1.3` | decision | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.139 | 0.0274 |
| `tencent/hy4.1-flash` (off) | gen | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 1.622 | 0.0050 |
| `z-ai/glm-5.3-flash` (low) | gen | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.312 | 0.0096 |
| `anthropic/claude-haiku-5.5` (low) | gen | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.435 | 0.0120 |
| `anthropic/claude-haiku-5.5` (medium) | gen | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.452 | 0.0120 |
| `openai/gpt-6-luna` (low) | gen | 93.8% / 93.8% | 1 / 1 | 0 / 0 | 0 | 0.449 | 0.0161 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | gen | 93.8% / 93.8% | 1 / 1 | 0 / 0 | 0 | 0.482 | 0.0221 |
| `openai/gpt-6-luna` (medium) | gen | 93.8% / 93.8% | 1 / 1 | 0 / 0 | 0 | 0.669 | 0.0232 |
| `mistralai/mistral-5-nano` (low) | gen | 93.8% / 93.8% | 1 / 1 | 0 / 0 | 0 | 0.589 | 0.0236 |
| `mistralai/mistral-5-flash` (low) | gen | 93.8% / 93.8% | 1 / 1 | 0 / 0 | 0 | 0.639 | 0.0395 |
| `subq/subq-savant-1.5` (low, direct) | gen | 93.8% / 87.5% | 0 / 1 | 1 / 0 | 1 | 1.597 | 0.0984 |
| `meta/muse-ember-1.1` (low) | gen | 93.8% / 87.5% | 1 / 2 | 0 / 0 | 0 | 0.583 | 0.0921 |
| `scaledown/extract` | extract | 87.5% / 87.5% | 2 / 2 | 0 / 0 | 0 | 20.800 | 0.0134 |
| `google/gemini-decision-2` | decision | 87.5% / 87.5% | 2 / 2 | 0 / 0 | 0 | 0.232 | 0.0169 |

## ScaleDown Summarize vs. Generative LLMs (query distillation + non-raw card synopses, 4 cases × 2 passes)

| Model / setting | Kind | Pass / 8 | Privacy leaks | Errors | p50 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- |
| `z-ai/glm-5.3-flash` (low) | gen | **8 / 8** | 0 | 0 | **0.495** | **0.0153** |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | gen | **8 / 8** | 0 | 0 | 0.658 | 0.0300 |
| `anthropic/claude-haiku-5.5` (medium) | gen | **8 / 8** | 0 | 0 | 0.559 | 0.0361 |
| `anthropic/claude-haiku-5.5` (low) | gen | **8 / 8** | 0 | 0 | 0.622 | 0.0371 |
| `openai/gpt-6-luna` (low) | gen | **8 / 8** | 0 | 0 | 1.393 | 0.0427 |
| `openai/gpt-6-luna` (medium) | gen | **8 / 8** | 0 | 0 | 2.079 | 0.0500 |
| `mistralai/mistral-5-nano` (low) | gen | **8 / 8** | 0 | 0 | 1.060 | 0.0595 |
| `mistralai/mistral-5-flash` (low) | gen | **8 / 8** | 0 | 0 | 1.056 | 0.0978 |
| `meta/muse-ember-1.1` (low) | gen | **8 / 8** | 0 | 0 | 0.904 | 0.1430 |
| `tencent/hy4.1-flash` (off) | gen | 7 / 8 | 0 | 0 | 1.589 | 0.0109 |
| `scaledown/summarize` | summarize | 5 / 8 | 0 | 0 | 20.837 | 0.0090 |

## Evidence archive

- `Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-full-slate-verify-answer-grade-privacy.zip` · 3 files, SHA-256 starts `a90b661b9bc2ae38`.
- `Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-full-slate-savant-nace-supplement.zip` · 3 files, SHA-256 starts `35a715c6f1e8a609`.
