---
summary: "Stage 7B.2 results for triage, attachment gating, private papers, meeting fluff and question routing."
kind: decision
status: stale
read-when: auditing the partial 2026-12-31 Stage 7B run superseded by 2027-01-01-oracle-v4-full-slate-decision-first-seats.md
---

> **Superseded (2027-01-01):** Replaced by the full-slate run in [2027-01-01-oracle-v4-full-slate-decision-first-seats.md](2027-01-01-oracle-v4-full-slate-decision-first-seats.md).

# Oracle v4 decision-first seats (2026-12-31)

Date (EST) · 2026-12-31. Albert named the owner-locked slates in [Stage 7B.1](../../plan_oracle_greenfield_operational_brain.md) ([#3358](https://github.com/u2giants/theoracle/issues/3358), parent [#3324](https://github.com/u2giants/theoracle/issues/3324)).

## Decision

Use `liquid/d1.3-ultra` first and `google/gemini-decision-2` as backup for all five seats.
For triage, apply that choice to the privacy first look and treat operation, domain and alert labels as signals requiring further checks. Both Decision models missed zero private cases. Haiku missed one.
For attachments, private papers and meeting fluff, Gemini matched all labels on both passes. The generative runs did not improve the measured quality and generally took longer. The 20-token meeting chat cap yielded unusable responses for three candidates, so those scores apply to that configuration.
For question routing, reject the regex as the sole router (12/19 right, 50% on Chinese fixtures). HY4.1 and DeepSeek matched both perfect Decision runs, with higher latency. Use the selected routes only after the Stage 7B.3 wiring and live checks.

## Sample and truth

The harness provides the expected label for each frozen case. The fixtures are focused cases for each seat. Attachment truth includes the email-text evidence condition and the business reports exception.
For other attachments without an operational or business-process indication in the email text, the gate should decline the fetch.
[OPS-14, settled](https://github.com/popcre/shared-db/blob/main/docs/business-rules/company-operations-and-systems-of-record.md#ops-14-which-email-attachments-oracle-may-read).

OpenRouter requests used `provider.data_collection='deny'` and `provider.zdr=true`. Decisions used `/api/alpha/decisions` and generative models used `/api/v1/chat/completions`. The regex ran locally. The main Batch A chat cap was 500 tokens. Effort appears beside the model where specified. DeepSeek quantization was not pinned by these harnesses. Decision models are `liquid/d1.3-ultra` and `google/gemini-decision-2`.
P1 / P2 shows the two passes separately where available. Misses include unusable results. Error counts and latency summarize both passes. Equal scores alone do not establish identical outputs.
Drex Max v2.5 and SubQ Snap 1.3 were absent from the OpenRouter catalog. Benchmark them when their direct Nace and SubQ seats are routed. ScaleDown Classify and other slate configurations absent from the tables have no score in this evidence.

## ops_triage

12 labelled messages across two passes, giving 24 decisions per model and six private-case opportunities across both passes. The harness pools accuracy by field and does not report per-pass stability. Field misses are operation / domain / alert, each out of 24.

| Model / setting | Operation accuracy | Domain accuracy | Alert accuracy | Field misses | Private missed / 6 | Errors | p50 (s) | p95 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | 75.00% | 75.00% | 83.33% | 6 / 6 / 4 | 0 | 0 | 0.473 | 0.544 | 0.0116 |
| `google/gemini-decision-2` | 50.00% | 75.00% | 100.00% | 12 / 6 / 0 | 0 | 0 | 0.958 | 1.187 | 0.0451 |
| `anthropic/claude-haiku-5.5` (low) | 91.67% | 83.33% | 75.00% | 2 / 4 / 6 | 1 | 0 | 0.49 | 1.805 | 0.0344 |
| `tencent/hy4.1-flash` (off) | 75.00% | 75.00% | 75.00% | 6 / 6 / 6 | 0 | 0 | 1.643 | 1.981 | 0.008 |
| `meta/muse-ember-1.1` (low) | 54.17% | 45.83% | 41.67% | 11 / 13 / 14 | 0 | 9 | 1.2 | 1.572 | 0.1481 |
| `deepseek/deepseek-v4.1-flash-1214` (low) | 79.17% | 83.33% | 66.67% | 5 / 4 / 8 | 0 | 1 | 0.869 | 1.647 | 0.0379 |

## ops_attachment_gate

14 labelled attachment cases per pass.

| Model / setting | Accuracy P1 / P2 | Misses P1 / P2 | Missed useful P1 / P2 | False fetch P1 / P2 | Errors | p50 (s) | p95 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 / 0 | 0 | 0.129 | 0.156 | 0.0052 |
| `google/gemini-decision-2` | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 / 0 | 0 | 0.239 | 0.361 | 0.0155 |
| `anthropic/claude-haiku-5.5` (low) | 100.00% / 92.86% | 0 / 1 | 0 / 0 | 0 / 1 | 0 | 0.451 | 0.698 | 0.0108 |
| `tencent/hy4.1-flash` (off) | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 / 0 | 0 | 1.694 | 9.658 | 0.0043 |
| `meta/muse-ember-1.1` (low) | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 / 0 | 0 | 0.537 | 0.913 | 0.0677 |
| `deepseek/deepseek-v4.1-flash-1214` (low) | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 / 0 | 0 | 0.413 | 0.654 | 0.0183 |

## ops_private_papers

14 labelled document cases per pass.

| Model / setting | Accuracy P1 / P2 | Misses P1 / P2 | Missed private P1 / P2 | Wrongly blocked P1 / P2 | Errors | p50 (s) | p95 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 / 0 | 0 | 0.127 | 0.157 | 0.0057 |
| `google/gemini-decision-2` | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 / 0 | 0 | 0.239 | 0.288 | 0.0164 |
| `anthropic/claude-haiku-5.5` (low) | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 / 0 | 0 | 0.423 | 0.57 | 0.0131 |
| `tencent/hy4.1-flash` (off) | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 / 0 | 0 | 1.692 | 1.862 | 0.0049 |
| `meta/muse-ember-1.1` (low) | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 / 0 | 0 | 0.593 | 0.767 | 0.0802 |
| `deepseek/deepseek-v4.1-flash-1214` (low) | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 / 0 | 0 | 0.425 | 0.736 | 0.0243 |

## ops_meeting_fluff

16 labelled meeting snippets per pass. False drops count explicit wrong drops. Unusable outputs are in the misses and errors columns.

| Model / setting | Accuracy P1 / P2 | Misses P1 / P2 | False drops P1 / P2 | Errors | p50 (s) | p95 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 | 0.12 | 0.199 | 0.0045 |
| `google/gemini-decision-2` | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 | 0.215 | 0.34 | 0.0144 |
| `meta/muse-ember-1.1` (low) | 0.00% / 0.00% | 16 / 16 | 0 / 0 | 32 | 0.467 | 1.021 | 0.0107 |
| `mistralai/mistral-5-nano` (off) | 0.00% / 0.00% | 16 / 16 | 0 / 0 | 32 | 0.04 | 0.064 | 0.0 |
| `tencent/hy4.1-flash` (off) | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 | 1.607 | 2.136 | 0.0042 |
| `z-ai/glm-5.3-flash` | 0.00% / 0.00% | 16 / 16 | 0 / 0 | 32 | 0.319 | 1.784 | 0.009 |

## ops_question_route

19 labelled English and Chinese questions per pass across eight question shapes. The deterministic baseline score is repeated for comparison.

| Model / setting | Accuracy P1 / P2 | Misses P1 / P2 | Class | Chinese accuracy | Errors | p50 (s) | p95 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `deterministic_regex` | 63.16% / 63.16% | 7 / 7 | regex | 50.00% | 0 | 0.0 | 0.0 | 0.0 |
| `liquid/d1.3-ultra` | 100.00% / 100.00% | 0 / 0 | decision | 100.00% | 0 | 0.138 | 0.289 | 0.0064 |
| `google/gemini-decision-2` | 100.00% / 100.00% | 0 / 0 | decision | 100.00% | 0 | 0.248 | 0.325 | 0.0229 |
| `anthropic/claude-haiku-5.5` (low) | 94.74% / 100.00% | 1 / 0 | generative | 100.00% | 0 | 0.464 | 0.733 | 0.0141 |
| `tencent/hy4.1-flash` (off) | 100.00% / 100.00% | 0 / 0 | generative | 100.00% | 0 | 1.656 | 2.418 | 0.0055 |
| `meta/muse-ember-1.1` (low) | 94.74% / 94.74% | 1 / 1 | generative | 100.00% | 2 | 0.579 | 1.303 | 0.0819 |
| `z-ai/glm-5.3-flash` (low) | 94.74% / 94.74% | 1 / 1 | generative | 100.00% | 0 | 0.319 | 0.69 | 0.0103 |
| `deepseek/deepseek-v4.1-flash-1214` (low) | 100.00% / 100.00% | 0 / 0 | generative | 100.00% | 0 | 0.44 | 0.83 | 0.0242 |

## Evidence archive

- `Dropbox/ai/bake-offs/theoracle/2026-12-31-oracle-v4-stage7b-batch-a-route-cred-attach-papers-triage.zip` · 2 files, SHA-256 starts `7949250d0ad4f98a`.
- `Dropbox/ai/bake-offs/theoracle/2026-12-31-oracle-v4-stage7b-batch-d-fluff-private-vision-embed.zip` · 3 files, SHA-256 starts `19cc1bf2af28b439`.

The Batch A archive contains the labelled harness and aggregate results. It has no separate raw response file.
