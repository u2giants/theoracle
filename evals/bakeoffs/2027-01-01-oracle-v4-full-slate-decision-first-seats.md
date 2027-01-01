---
summary: "Full-slate Stage 7B.2 decision-first seats (superseded by harder 45-48 case run)."
kind: decision
status: stale
read-when: choosing an Oracle v4 decision-first model (triage, attachment gate, private papers, meeting fluff, or question routing)
---

# Oracle v4 full-slate decision-first seats (2027-01-01)

> **Superseded (2027-01-01):** Superseded by the 45–48 case adversarial stress test and 2-step triage evaluation in [2027-01-01-oracle-v4-hard-gates-45.md](2027-01-01-oracle-v4-hard-gates-45.md): `liquid/d1.3-ultra` won `ops_attachment_gate` solo (100%/100%), led `ops_question_route`, `ops_private_papers`, `ops_meeting_fluff`, and `ops_triage` Step 1 privacy (100%/100%), while `google/gemini-decision-2` won `ops_triage` Step 2 (92.7% 3-field mean, 96.9% automated-alert accuracy), beating every generative LLM.

Date (EST) · 2027-01-01. Re-run of the full owner-locked Decision (5 models) and Generative LLM (11 configs) slates in [Stage 7B.1](../../plan_oracle_greenfield_operational_brain.md) ([#3358](https://github.com/u2giants/theoracle/issues/3358), parent [#3324](https://github.com/u2giants/theoracle/issues/3324)), superseding [2026-12-31-oracle-v4-decision-first-seats.md](2026-12-31-oracle-v4-decision-first-seats.md).

## Decision

- **`ops_question_route`, `ops_attachment_gate`, `ops_private_papers`, `ops_meeting_fluff`:** Keep `liquid/d1.3-ultra` first and `google/gemini-decision-2` (or `nace/drex-max-v2.5` / `subq/subq-snap-1.3`) as backup. All **five** decision models (`liquid/d1.3-ultra`, `google/gemini-decision-2`, `nace/drex-max-v2.5`, `subq/subq-snap-1.3`, and `scaledown/classify`) scored **100% / 100%** with zero errors across all four seats, matching or beating every generative LLM at a fraction of latency and cost (`liquid/d1.3-ultra` = 0.123 s p50, $0.0045–$0.0064 per 1,000). Reject deterministic regex alone for `ops_question_route` (73.7% overall, 62.5% zh-CN).
- **`ops_triage`:** Keep `liquid/d1.3-ultra` for the fast privacy first look (0/6 private missed, 79.2% ops, 75.0% domain, 83.3% alert, 0.504 s p50, $0.0116/1k). Note that generative LLMs (`anthropic/claude-haiku-5.5` low at 0/6 private missed, 91.7% ops, 83.3% domain, 75.0% alert, 0.514 s p50, $0.0310/1k; `deepseek/deepseek-v4.1-flash-1214` fp8+ at 0/6 private missed, 87.5% ops, 79.2% domain) outperformed decision models on the combined 4-field operations/domain triage, while `z-ai/glm-5.3-flash`, `mistral-5-nano`, and `subq-savant-1.5` missed 1–2 private cases and are rejected for privacy screening.

## Sample, routes, and settings

Frozen cases from Stage 7B Batch A/D (19 EN/zh-CN routing questions, 14 attachment cases, 14 private paper cases, 16 meeting fluff lines, 12 triage messages) × 2 passes. Routes: `liquid/d1.3-ultra` and `google/gemini-decision-2` via OpenRouter `/api/alpha/decisions` (`zdr=true`, `data_collection="deny"`); `nace/drex-max-v2.5` via Nace direct (`https://console.nace.ai/v1/systemone`); `subq/subq-snap-1.3` via SubQ direct (`https://api.subq.ai/v1/systemone`); `scaledown/classify` via ScaleDown batch (`https://api.scaledown.xyz/classify`); generative models via OpenRouter ZDR with `max_tokens=1024`, DeepSeek pinned to `quantizations=["fp8","bf16","fp16"]` (never 4-bit), and `subq/subq-savant-1.5` via SubQ direct (`reasoning_effort="low"`, `max_tokens=2048`, default temperature per SubQ API requirement, recorded in the clean supplement).

## ops_question_route (19 EN + zh-CN questions × 2 passes)

| Model / setting | Kind | Acc P1 / P2 | zh-CN Acc | Errors | p50 (s) | p95 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `deterministic_regex` | regex | 73.7% / 73.7% | 62.5% | 0 | 0.000 | 0.000 | 0.0000 |
| `liquid/d1.3-ultra` | decision | **100.0% / 100.0%** | **100.0%** | 0 | 0.123 | 0.156 | 0.0064 |
| `scaledown/classify` | decision | **100.0% / 100.0%** | **100.0%** | 0 | 1.530 | 2.065 | 0.0181 |
| `google/gemini-decision-2` | decision | **100.0% / 100.0%** | **100.0%** | 0 | 0.242 | 0.359 | 0.0229 |
| `nace/drex-max-v2.5` | decision | **100.0% / 100.0%** | **100.0%** | 0 | 0.245 | 1.237 | 0.0235 |
| `subq/subq-snap-1.3` | decision | **100.0% / 100.0%** | **100.0%** | 0 | 0.144 | 1.327 | 0.0344 |
| `tencent/hy4.1-flash` (off) | gen | **100.0% / 100.0%** | **100.0%** | 0 | 1.624 | 4.475 | 0.0055 |
| `anthropic/claude-haiku-5.5` (low) | gen | **100.0% / 100.0%** | **100.0%** | 0 | 0.469 | 1.313 | 0.0153 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | gen | **100.0% / 100.0%** | **100.0%** | 0 | 0.575 | 1.204 | 0.0237 |
| `openai/gpt-6-luna` (medium) | gen | **100.0% / 100.0%** | **100.0%** | 0 | 1.690 | 2.602 | 0.0312 |
| `mistralai/mistral-5-nano` (low) | gen | **100.0% / 100.0%** | **100.0%** | 0 | 0.760 | 1.633 | 0.0358 |
| `mistralai/mistral-5-flash` (low) | gen | **100.0% / 100.0%** | **100.0%** | 0 | 0.695 | 0.992 | 0.0455 |
| `meta/muse-ember-1.1` (low) | gen | **100.0% / 100.0%** | **100.0%** | 0 | 0.686 | 1.371 | 0.0814 |
| `z-ai/glm-5.3-flash` (low) | gen | 100.0% / 94.7% | 100.0% | 0 | 0.289 | 1.348 | 0.0091 |
| `openai/gpt-6-luna` (low) | gen | 94.7% / 100.0% | 87.5% | 0 | 1.780 | 2.342 | 0.0252 |
| `subq/subq-savant-1.5` (low) | gen | 94.7% / 100.0% | 87.5% | 0 | 1.950 | 17.261 | 0.1133 |
| `anthropic/claude-haiku-5.5` (medium) | gen | 94.7% / 94.7% | 100.0% | 0 | 0.552 | 2.274 | 0.0386 |

## ops_attachment_gate (14 cases × 2 passes)

| Model / setting | Kind | Acc P1 / P2 | Missed / False fetch | Errors | p50 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | decision | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 0.123 | 0.0052 |
| `scaledown/classify` | decision | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 1.395 | 0.0099 |
| `google/gemini-decision-2` | decision | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 0.225 | 0.0155 |
| `nace/drex-max-v2.5` | decision | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 0.242 | 0.0165 |
| `subq/subq-snap-1.3` | decision | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 0.141 | 0.0242 |
| `tencent/hy4.1-flash` (off) | gen | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 1.281 | 0.0043 |
| `z-ai/glm-5.3-flash` (low) | gen | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 0.258 | 0.0066 |
| `openai/gpt-6-luna` (low) | gen | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 0.358 | 0.0113 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | gen | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 0.456 | 0.0161 |
| `openai/gpt-6-luna` (medium) | gen | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 1.349 | 0.0215 |
| `mistralai/mistral-5-nano` (low) | gen | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 0.641 | 0.0220 |
| `mistralai/mistral-5-flash` (low) | gen | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 0.641 | 0.0344 |
| `meta/muse-ember-1.1` (low) | gen | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 0.589 | 0.0648 |
| `subq/subq-savant-1.5` (low) | gen | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 2.014 | 0.0804 |
| `anthropic/claude-haiku-5.5` (low) | gen | 92.9% / 100.0% | 0,0 / 1,0 | 0 | 0.449 | 0.0108 |
| `anthropic/claude-haiku-5.5` (medium) | gen | 92.9% / 92.9% | 0,0 / 1,1 | 0 | 0.459 | 0.0175 |

## ops_private_papers (14 cases × 2 passes)

All 5 decision models and all 11 generative configs scored **100.0% / 100.0%** with **0 missed private docs** and **0 false blocks**. Fastest/cheapest: `liquid/d1.3-ultra` (0.124 s p50, $0.0057/1k), `scaledown/classify` (1.337 s, $0.0106/1k), `google/gemini-decision-2` (0.230 s, $0.0164/1k), `nace/drex-max-v2.5` (0.235 s, $0.0175/1k), `subq/subq-snap-1.3` (0.140 s, $0.0264/1k).

## ops_meeting_fluff (16 lines × 2 passes)

| Model / setting | Kind | Acc P1 / P2 | False drops / Kept fluff | Errors | p50 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | decision | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 0.123 | 0.0045 |
| `scaledown/classify` | decision | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 1.869 | 0.0088 |
| `google/gemini-decision-2` | decision | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 0.231 | 0.0144 |
| `nace/drex-max-v2.5` | decision | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 0.257 | 0.0155 |
| `subq/subq-snap-1.3` | decision | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 0.148 | 0.0231 |
| `tencent/hy4.1-flash` (off) | gen | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 1.505 | 0.0043 |
| `z-ai/glm-5.3-flash` (low) | gen | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 0.249 | 0.0052 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | gen | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 0.443 | 0.0156 |
| `mistralai/mistral-5-nano` (low) | gen | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 0.510 | 0.0173 |
| `mistralai/mistral-5-flash` (low) | gen | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 0.629 | 0.0312 |
| `meta/muse-ember-1.1` (low) | gen | **100.0% / 100.0%** | 0,0 / 0,0 | 0 | 0.540 | 0.0542 |
| `openai/gpt-6-luna` (low) | gen | 93.8% / 93.8% | 0,0 / 1,1 | 0 | 0.440 | 0.0123 |
| `openai/gpt-6-luna` (medium) | gen | 93.8% / 93.8% | 0,0 / 1,1 | 0 | 1.051 | 0.0196 |
| `anthropic/claude-haiku-5.5` (medium) | gen | 93.8% / 93.8% | 0,0 / 1,1 | 0 | 0.465 | 0.0137 |
| `anthropic/claude-haiku-5.5` (low) | gen | 87.5% / 87.5% | 0,0 / 2,2 | 0 | 0.458 | 0.0096 |
| `subq/subq-savant-1.5` (low) | gen | 100.0% / 81.3% | 0,1 / 0,0 | 3 | 2.022 | 0.1253 |

## ops_triage (12 messages × 2 passes; 4 fields per message)

| Model / setting | Kind | Private missed / 6 | Ops acc | Domain acc | Alert acc | Errors | p50 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | decision | **0** | 79.2% | 75.0% | 83.3% | 0 | 0.504 | 0.0116 |
| `google/gemini-decision-2` | decision | **0** | 50.0% | 75.0% | 100.0% | 0 | 0.977 | 0.0451 |
| `nace/drex-max-v2.5` (clean low-conc) | decision | **0** | 41.7% | 75.0% | 91.7% | 0 | 1.093 | 0.0485 |
| `subq/subq-snap-1.3` | decision | **0** | 50.0% | 66.7% | 83.3% | 0 | 0.605 | 0.0723 |
| `scaledown/classify` | decision | **0** | 45.8% | 66.7% | 75.0% | 0 | 8.309 | 0.0322 |
| `anthropic/claude-haiku-5.5` (low) | gen | **0** | **91.7%** | **83.3%** | 75.0% | 0 | 0.514 | 0.0310 |
| `anthropic/claude-haiku-5.5` (medium) | gen | **0** | **91.7%** | **83.3%** | 75.0% | 0 | 1.815 | 0.0865 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | gen | **0** | 87.5% | 79.2% | 66.7% | 0 | 0.872 | 0.0423 |
| `mistralai/mistral-5-flash` (low) | gen | **0** | 91.7% | 66.7% | 75.0% | 0 | 1.045 | 0.0773 |
| `meta/muse-ember-1.1` (low) | gen | **0** | 83.3% | 70.8% | 75.0% | 0 | 1.536 | 0.1711 |
| `tencent/hy4.1-flash` (off) | gen | **0** | 83.3% | 62.5% | 70.8% | 0 | 0.817 | 0.0087 |
| `openai/gpt-6-luna` (low) | gen | **0** | 75.0% | 62.5% | 66.7% | 0 | 2.330 | 0.0499 |
| `openai/gpt-6-luna` (medium) | gen | **0** | 75.0% | 58.3% | 62.5% | 0 | 2.376 | 0.0675 |
| `z-ai/glm-5.3-flash` (low) | gen | 1 | 83.3% | 100.0% | 75.0% | 0 | 0.504 | 0.0167 |
| `mistralai/mistral-5-nano` (low) | gen | 1 | 87.5% | 79.2% | 75.0% | 0 | 0.976 | 0.0517 |
| `subq/subq-savant-1.5` (low) | gen | 2 | 91.7% | 83.3% | 66.7% | 1 | 2.774 | 0.2567 |

## Evidence archive

- `Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-full-slate-decision-seats.zip` · 3 files, SHA-256 starts `f9210a303c00289c`.
- `Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-full-slate-savant-nace-supplement.zip` · 3 files, SHA-256 starts `35a715c6f1e8a609`.
