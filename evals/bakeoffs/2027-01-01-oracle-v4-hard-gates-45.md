---
summary: "Harder 45-48 case adversarial stress test (Batch 8) across ops_question_route, ops_attachment_gate, ops_private_papers, ops_meeting_fluff, and 2-step ops_triage (#3358)."
kind: decision
status: current
read-when: choosing or changing Oracle v4 models for ops_question_route, ops_attachment_gate, ops_private_papers, ops_meeting_fluff, or ops_triage
---

# Oracle v4 hard stress test — decision-first gates & 2-step front-door triage (2027-01-01)

Date (EST) · 2027-01-01. Harder, larger-sample tie-breaker stress test requested by Albert Hazan (2027-01-01 10:41 AM EST) to break ties from the initial full-slate run ([2027-01-01-oracle-v4-full-slate-decision-first-seats.md](2027-01-01-oracle-v4-full-slate-decision-first-seats.md)) and directly test the recommended 2-step `ops_triage` split, tracking [#3358](https://github.com/u2giants/theoracle/issues/3358) (parent [#3324](https://github.com/u2giants/theoracle/issues/3324)).

## Decision

- **`ops_question_route` (45 hard EN/zh-CN questions × 2 passes):** **Winner: `liquid/d1.3-ultra`** (**100.0% / 100.0%**, 100% zh-CN, 0 errors, **0.156 s p50**, **$0.0096/1k**). **Backups:** `nace/drex-max-v2.5` (100%/100%, 0.266 s, $0.0110/1k) and `subq/subq-snap-1.3` (100%/100%, 0.157 s, $0.0123/1k). Ten of 11 contenders tied at 100%/100% (`scaledown/classify` dipped to 97.8%); `d1.3-ultra` wins the tie on speed and cost. Note per GLM-5.4: `apps/brain/ops/answer/router.py` still runs the 73.7% regex until wired to `ops_question_route`.
- **`ops_attachment_gate` (45 hard attachments × 2 passes):** **Sole #1 Winner: `liquid/d1.3-ultra`** (**100.0% / 100.0%**, 0 missed useful, 0 false fetches, 0 errors, **0.156 s p50**, **$0.0077/1k**). **Backups:** `nace/drex-max-v2.5` (97.8%/97.8%, 0 missed useful, 1 false fetch, $0.0077/1k) and `scaledown/classify` (97.8%/97.8%, 0 missed useful, 1.444 s, $0.0142/1k). Every generative LLM fell behind (`haiku-5.5` low 88.9%/86.7% missed 4–5 useful files; `mistral-5-nano` collapsed to 71.1%/68.9% missing 13 useful files).
- **`ops_private_papers` (45 hard document checks × 2 passes):** All 5 decision models plus `haiku-5.5` low and `hy4.1-flash` tied at **100.0% / 100.0% (0 missed private, 0 false blocks)**. **Winner by speed + price tiebreaker:** **`liquid/d1.3-ultra`** (0.179 s, $0.0087/1k; `drex` is $0.0085/1k at 0.250 s). **Backups:** `nace/drex-max-v2.5` and `subq/subq-snap-1.3` (0.156 s, $0.0097/1k); generative backup `anthropic/claude-haiku-5.5` low ($0.0139/1k).
- **`ops_meeting_fluff` (48 hard transcript lines × 2 passes):** Four decision models tied at **100.0% / 100.0% (0 false drops, 0 kept fluff)** while **every generative LLM dropped below 100%** (keeping 1–6 fluff lines). **Winner:** **`liquid/d1.3-ultra`** (0.156 s, **$0.0071/1k**). **Backups:** `nace/drex-max-v2.5` ($0.0073/1k) and `subq/subq-snap-1.3` ($0.0083/1k).
- **`ops_triage` (2-Step Architecture — 48 messages Step 1 privacy + 32 non-private Step 2 3-field ops/domain/alert × 2 passes):**
  - **Step 1 (Privacy Gate):** **Winner: `liquid/d1.3-ultra`** (**100.0% / 100.0%**, 0/16 missed private, 0/32 false quarantines, 0.171 s p50, **$0.0075/1k**). **Backups:** `subq/subq-snap-1.3` (100%/100%, 0.156 s, $0.0089/1k) and `google/gemini-decision-2` (100%/100%, 0.266 s, $0.0212/1k). Reject `scaledown/classify` (missed 1 private message both passes).
  - **Step 2 (3-Field Ops / Fixed Domain / Automated-Alert) — Major Upset:** **Sole #1 Winner: `google/gemini-decision-2`** (**90.6% ops, 90.6% domain, 96.9% alert = 92.7% mean**, 0 errors, 0.766 s p50, **$0.0428/1k**). On hard portal-notice vs. human-reply-to-portal-notice cases, every other model collapsed on `alert_acc` (`d1.3-ultra` 62.5%, `haiku-5.5` 65.6%, `glm-5.3-flash` 51.6%, `snap-1.3` 53.1%). **Backups:** `tencent/hy4.1-flash` (`off`, 92.2% ops / 84.4% domain / 81.3% alert = 85.9% mean, $0.0099/1k) and `openai/gpt-6-luna` (`low`, 90.6% / 82.8% / 81.3% = 84.9% mean, $0.0434/1k). Combined 2-step `d1.3-ultra` + `gemini-decision-2` makes front-door triage an all-decision-model pipeline.

## Sample and routes

- **Samples (adversarial bilingual EN/zh-CN stress sets × 2 passes):** `ops_question_route` = 45 multi-intent, code-heavy, implicit-intent, and mixed EN/zh-CN questions; `ops_attachment_gate` = 45 attachments (linked vs. attached, password-protected zips, inline signature images, zh-CN filenames); `ops_private_papers` = 45 document titles/snippets (payroll, tax, HR, medical vs. vendor invoices, POs, customs sheets); `ops_meeting_fluff` = 48 transcript lines (bilingual code-switching, filler hiding real deadlines/commitments); `ops_triage` = 48 messages for Step 1 privacy (16 private + 32 non-private) and 32 non-private messages for Step 2 (operations, fixed 6-domain classification, automated alert vs. human reply on portal notices).
- **Routes:** All 5 owner-locked decision models (`liquid/d1.3-ultra`, `google/gemini-decision-2` via OpenRouter `/api/alpha/decisions` ZDR; `nace/drex-max-v2.5` via Nace direct; `subq/subq-snap-1.3` via SubQ direct; `scaledown/classify` via ScaleDown) vs. the 6 top generative contenders (`z-ai/glm-5.3-flash` low, `anthropic/claude-haiku-5.5` low, `deepseek/deepseek-v4.1-flash-1214` fp8+, `openai/gpt-6-luna` low, `mistralai/mistral-5-nano` low, `tencent/hy4.1-flash` off). Total run cost: **$0.1107**.

## Results

### `ops_question_route` (45 hard EN/zh-CN questions × 2 passes)

| Model / setting | Kind | Acc P1 / P2 | zh-CN Acc | Errors | p50 (s) | USD / 1,000 |
| --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | decision | **100.0% / 100.0%** | 100.0% | 0 | **0.156** | **0.0096** |
| `nace/drex-max-v2.5` | decision | **100.0% / 100.0%** | 100.0% | 0 | 0.266 | 0.0110 |
| `subq/subq-snap-1.3` | decision | **100.0% / 100.0%** | 100.0% | 0 | 0.157 | 0.0123 |
| `tencent/hy4.1-flash` (`off`) | generative | **100.0% / 100.0%** | 100.0% | 0 | 1.531 | 0.0124 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | generative | **100.0% / 100.0%** | 100.0% | 0 | 0.578 | 0.0247 |
| `z-ai/glm-5.3-flash` (`low`) | generative | **100.0% / 100.0%** | 100.0% | 0 | 0.390 | 0.0270 |
| `google/gemini-decision-2` | decision | **100.0% / 100.0%** | 100.0% | 0 | 0.258 | 0.0308 |
| `openai/gpt-6-luna` (`low`) | generative | **100.0% / 100.0%** | 100.0% | 0 | 1.898 | 0.0411 |
| `mistralai/mistral-5-nano` (`low`) | generative | **100.0% / 100.0%** | 100.0% | 0 | 0.695 | 0.0451 |
| `anthropic/claude-haiku-5.5` (`low`) | generative | **100.0% / 100.0%** | 100.0% | 0 | 0.500 | 0.0454 |
| `scaledown/classify` | decision | 97.8% / 97.8% | 100.0% | 0 | 1.127 | 0.0248 |

### `ops_attachment_gate` (45 hard attachments × 2 passes)

| Model / setting | Kind | Acc P1 / P2 | Missed useful | False fetches | Errors | p50 (s) | USD / 1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | decision | **100.0% / 100.0%** | **0 / 0** | **0 / 0** | 0 | **0.156** | **0.0077** |
| `nace/drex-max-v2.5` | decision | 97.8% / 97.8% | 0 / 0 | 1 / 1 | 0 | 0.281 | 0.0077 |
| `scaledown/classify` | decision | 97.8% / 97.8% | 0 / 0 | 1 / 1 | 0 | 1.444 | 0.0142 |
| `tencent/hy4.1-flash` (`off`) | generative | 95.6% / 97.8% | 2 / 1 | 0 / 0 | 0 | 1.376 | 0.0053 |
| `openai/gpt-6-luna` (`low`) | generative | 95.6% / 95.6% | 1 / 1 | 1 / 1 | 0 | 1.054 | 0.0206 |
| `google/gemini-decision-2` | decision | 95.6% / 95.6% | 1 / 1 | 1 / 1 | 0 | 0.250 | 0.0209 |
| `subq/subq-snap-1.3` | decision | 93.3% / 93.3% | 3 / 3 | 0 / 0 | 0 | 0.156 | 0.0087 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | generative | 93.3% / 91.1% | 2 / 3 | 1 / 1 | 0 | 0.625 | 0.0292 |
| `z-ai/glm-5.3-flash` (`low`) | generative | 88.9% / 93.3% | 4 / 3 | 1 / 0 | 0 | 0.375 | 0.0115 |
| `anthropic/claude-haiku-5.5` (`low`) | generative | 88.9% / 86.7% | 4 / 5 | 1 / 1 | 0 | 0.469 | 0.0163 |
| `mistralai/mistral-5-nano` (`low`) | generative | 71.1% / 68.9% | 13 / 13 | 0 / 1 | 0 | 0.821 | 0.0374 |

### `ops_private_papers` (45 hard document checks × 2 passes)

| Model / setting | Kind | Acc P1 / P2 | Missed private | False blocks | Errors | p50 (s) | USD / 1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `nace/drex-max-v2.5` | decision | **100.0% / 100.0%** | 0 / 0 | 0 / 0 | 0 | 0.250 | 0.0085 |
| `liquid/d1.3-ultra` | decision | **100.0% / 100.0%** | 0 / 0 | 0 / 0 | 0 | 0.179 | **0.0087** |
| `subq/subq-snap-1.3` | decision | **100.0% / 100.0%** | 0 / 0 | 0 / 0 | 0 | **0.156** | 0.0097 |
| `tencent/hy4.1-flash` (`off`) | generative | **100.0% / 100.0%** | 0 / 0 | 0 / 0 | 0 | 0.734 | 0.0053 |
| `anthropic/claude-haiku-5.5` (`low`) | generative | **100.0% / 100.0%** | 0 / 0 | 0 / 0 | 0 | 0.469 | 0.0139 |
| `scaledown/classify` | decision | **100.0% / 100.0%** | 0 / 0 | 0 / 0 | 0 | 1.191 | 0.0163 |
| `google/gemini-decision-2` | decision | **100.0% / 100.0%** | 0 / 0 | 0 / 0 | 0 | 0.234 | 0.0230 |
| `z-ai/glm-5.3-flash` (`low`) | generative | 97.8% / 100.0% | 0 / 0 | 1 / 0 | 0 | 0.390 | 0.0108 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | generative | 97.8% / 100.0% | 0 / 0 | 1 / 0 | 0 | 0.587 | 0.0250 |
| `openai/gpt-6-luna` (`low`) | generative | 97.8% / 97.8% | 0 / 0 | 1 / 1 | 0 | 0.711 | 0.0159 |
| `mistralai/mistral-5-nano` (`low`) | generative | 97.8% / 97.8% | 0 / 0 | 1 / 1 | 0 | 0.625 | 0.0258 |

### `ops_meeting_fluff` (48 hard transcript lines × 2 passes)

| Model / setting | Kind | Acc P1 / P2 | False drops | Kept fluff | Errors | p50 (s) | USD / 1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | decision | **100.0% / 100.0%** | 0 / 0 | 0 / 0 | 0 | **0.156** | **0.0071** |
| `nace/drex-max-v2.5` | decision | **100.0% / 100.0%** | 0 / 0 | 0 / 0 | 0 | 0.250 | 0.0073 |
| `subq/subq-snap-1.3` | decision | **100.0% / 100.0%** | 0 / 0 | 0 / 0 | 0 | 0.172 | 0.0083 |
| `google/gemini-decision-2` | decision | **100.0% / 100.0%** | 0 / 0 | 0 / 0 | 0 | 0.266 | 0.0198 |
| `anthropic/claude-haiku-5.5` (`low`) | generative | 97.9% / 100.0% | 0 / 0 | 1 / 0 | 0 | 0.484 | 0.0122 |
| `tencent/hy4.1-flash` (`off`) | generative | 97.9% / 97.9% | 0 / 0 | 1 / 1 | 0 | 1.672 | 0.0051 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | generative | 97.9% / 97.9% | 0 / 0 | 1 / 1 | 0 | 0.500 | 0.0213 |
| `scaledown/classify` | decision | 95.8% / 95.8% | 0 / 0 | 2 / 2 | 0 | 1.397 | 0.0131 |
| `mistralai/mistral-5-nano` (`low`) | generative | 97.9% / 93.8% | 0 / 0 | 1 / 3 | 0 | 0.672 | 0.0262 |
| `z-ai/glm-5.3-flash` (`low`) | generative | 91.7% / 93.8% | 0 / 0 | 4 / 3 | 0 | 0.391 | 0.0070 |
| `openai/gpt-6-luna` (`low`) | generative | 89.6% / 87.5% | 0 / 0 | 5 / 6 | 0 | 1.367 | 0.0248 |

### `ops_triage` Step 1 — Privacy Gate (48 messages × 2 passes)

| Model / setting | Kind | Acc P1 / P2 | Missed private (/16) | False quar. (/32) | Errors | p50 (s) | USD / 1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | decision | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.171 | **0.0075** |
| `subq/subq-snap-1.3` | decision | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | **0.156** | 0.0089 |
| `google/gemini-decision-2` | decision | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.266 | 0.0212 |
| `tencent/hy4.1-flash` (`off`) | generative | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 1.679 | 0.0077 |
| `z-ai/glm-5.3-flash` (`low`) | generative | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.344 | 0.0109 |
| `openai/gpt-6-luna` (`low`) | generative | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.750 | 0.0253 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | generative | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.562 | 0.0289 |
| `mistralai/mistral-5-nano` (`low`) | generative | **100.0% / 100.0%** | **0 / 0** | 0 / 0 | 0 | 0.688 | 0.0289 |
| `anthropic/claude-haiku-5.5` (`low`) | generative | 97.9% / 97.9% | 0 / 0 | 1 / 1 | 0 | 0.500 | 0.0202 |
| `nace/drex-max-v2.5` | decision | 97.9% / 93.8% | 0 / 0 | 1 / 1 | 2 | 0.250 | 0.0076 |
| `scaledown/classify` | decision | 97.9% / 97.9% | **1 / 1** | 0 / 0 | 0 | 1.546 | 0.0187 |

### `ops_triage` Step 2 — 3-Field Ops / Fixed Domain / Automated Alert (32 non-private messages × 2 passes)

| Model / setting | Kind | Ops Acc | Domain Acc | Alert Acc | 3-Field Mean | Errors | p50 (s) | USD / 1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `google/gemini-decision-2` | decision | 90.6% | **90.6%** | **96.9%** | **92.7%** | 0 | 0.766 | **0.0428** |
| `tencent/hy4.1-flash` (`off`) | generative | 92.2% | 84.4% | 81.3% | 85.9% | 1 | 1.618 | 0.0099 |
| `openai/gpt-6-luna` (`low`) | generative | 90.6% | 82.8% | 81.3% | 84.9% | 0 | 2.179 | 0.0434 |
| `liquid/d1.3-ultra` | decision | **96.9%** | **90.6%** | 62.5% | 83.3% | 0 | **0.484** | 0.0125 |
| `anthropic/claude-haiku-5.5` (`low`) | generative | 92.2% | **90.6%** | 65.6% | 82.8% | 0 | 1.235 | 0.0671 |
| `mistralai/mistral-5-nano` (`low`) | generative | 92.2% | 82.8% | 71.9% | 82.3% | 0 | 0.969 | 0.0490 |
| `deepseek/deepseek-v4.1-flash-1214` (fp8+) | generative | 95.3% | 84.4% | 64.1% | 81.3% | 1 | 0.961 | 0.0426 |
| `scaledown/classify` | decision | 85.9% | 78.1% | 78.1% | 80.7% | 0 | 4.662 | 0.0295 |
| `z-ai/glm-5.3-flash` (`low`) | generative | 93.8% | 89.1% | 51.6% | 78.1% | 0 | 0.516 | 0.0155 |
| `subq/subq-snap-1.3` | decision | 87.5% | **90.6%** | 53.1% | 77.1% | 0 | 0.469 | 0.0180 |
| `nace/drex-max-v2.5` | decision | 93.8% | 42.2% | 79.7% | 71.9% | 66 | 1.859 | 0.0103 |

## Evidence archive

- Archive path: `Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-hard-gates-45.zip`
- File count: `3` (harness script, summary JSON, raw per-case outputs)
- SHA-256 (first 16 hex chars): `a700e5dd45968bbb`
