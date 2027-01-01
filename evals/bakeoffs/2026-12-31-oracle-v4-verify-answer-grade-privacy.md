---
summary: "Stage 7B.2 results for blind verification, bounded answer selection, evaluation grading, private cuts and credential screening."
kind: decision
status: stale
read-when: auditing the partial 2026-12-31 Stage 7B run superseded by 2027-01-01-oracle-v4-full-slate-verify-answer-grade-privacy.md
---

> **Superseded (2027-01-01):** Replaced by the full-slate run in [2027-01-01-oracle-v4-full-slate-verify-answer-grade-privacy.md](2027-01-01-oracle-v4-full-slate-verify-answer-grade-privacy.md).

# Oracle v4 verification, answers, grading and privacy (2026-12-31)

Date (EST) · 2026-12-31. Albert named the owner-locked slates in [Stage 7B.1](../../plan_oracle_greenfield_operational_brain.md) ([#3358](https://github.com/u2giants/theoracle/issues/3358), parent [#3324](https://github.com/u2giants/theoracle/issues/3324)).

## Decision

Use `liquid/d1.3-ultra` first for the five seats on these fixtures. Use the direct Haiku-labelled route as backup for blind verification and bounded sentence selection, the OpenRouter Haiku route for credential screening, and `google/gemini-decision-2` as backup for grading and private cuts.
Blind verify and grading prioritize zero false closures and zero false passes respectively. For credentials, reject regex alone and any tested configuration that missed a secret. For private cuts, reject configurations with unusable outputs. They show no safety proof even when their explicit missed-private count is zero. For answers, the choice is for selecting from supplied, verified sentences. Free-form synthesis has no result in this test. Require live routing and safety checks before cutover.

## Sample and routes

The harness provides the expected label for each frozen case. Decision models are `liquid/d1.3-ultra` and `google/gemini-decision-2`.
The credential and private-cut tests used the OpenRouter Decisions and Chat Completions endpoints with `provider.data_collection='deny'` and `provider.zdr=true`.
Verification, answer selection and grading used Oracle's Decision client and Chat Completions provider routing with model fallback disabled. The table preserves the exact submitted model labels, including the direct route aliases. OpenRouter flags do not describe those direct routes. The aggregate does not attest the final host or flags for every Batch B request. Batch B chat used temperature zero and caps of 15, 40 and 5 tokens respectively, with no explicit effort in that harness.
P1 / P2 shows the two passes separately where available. Misses include unusable results. Error counts and latency summarize both passes. Equal scores alone do not establish identical outputs.

Drex Max v2.5 and SubQ Snap 1.3 were absent from the OpenRouter catalog. Benchmark them when their direct Nace and SubQ seats are routed. ScaleDown Extract was unavailable in the Stage 7B.2 live probe (ReadTimeout / HTTP 403). ScaleDown Summarize and unlisted seat configurations have no recorded score.

## ops_blind_verify

16 labelled obligation states per pass. Truth specifies whether the available evidence supports closing the obligation.

| Model / setting | Accuracy P1 / P2 | Misses P1 / P2 | False closures P1 / P2 | Errors | p50 (s) | p95 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 | 0.126 | 0.16 | 0.0089 |
| `google/gemini-decision-2` | 93.75% / 93.75% | 1 / 1 | 0 / 0 | 0 | 0.217 | 0.296 | 0.0263 |
| `meta-direct/muse-ember-1.1` | 93.75% / 93.75% | 1 / 1 | 0 / 0 | 0 | 0.889 | 1.817 | 0.0985 |
| `deepseek/deepseek-v4.1-flash-1214` | 93.75% / 100.00% | 1 / 0 | 0 / 0 | 0 | 5.822 | 9.447 | 4.7273 |
| `openai-direct/gpt-6-luna` | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 | 4.839 | 6.576 | 4.0788 |
| `anthropic-direct/claude-haiku-5-5` | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 | 0.326 | 0.585 | 0.0273 |

## ops_answer

Six bounded evidence-selection questions per pass. Truth is the set of verified candidate sentences that answers each question. One question per pass should abstain. The harness pooled F1 and reported abstentions across both passes. It did not publish per-pass F1 or a wrong-sentence count. Latency and cost are per question, including all sentence decisions when applicable.

| Model / setting | Mean selection F1 | Correct abstentions / 2 | Failed abstentions | Errors | p50 (s) | p95 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | 0.8889 | 2 | 0 | 0 | 0.502 | 0.543 | 0.0167 |
| `google/gemini-decision-2` | 0.7778 | 2 | 0 | 0 | 0.935 | 1.113 | 0.055 |
| `anthropic-direct/claude-haiku-5-5` | 0.8333 | 2 | 0 | 0 | 1.097 | 3.434 | 0.081 |
| `meta-direct/muse-ember-1.1` | 0.7222 | 2 | 0 | 0 | 1.098 | 2.575 | 0.1535 |
| `deepseek/deepseek-v4.1-flash-1214` | 0.7500 | 2 | 0 | 0 | 5.337 | 35.16 | 4.636 |
| `openai-direct/gpt-6-luna` | 0.7778 | 2 | 0 | 0 | 3.227 | 5.459 | 5.0224 |

## ops_eval_grade

10 labelled answer-and-rubric pairs per pass. Truth requires all rubric conditions, including precise POP terminology such as concept approval, PPS approval, pre-production approval and buyer approval.

| Model / setting | Accuracy P1 / P2 | Misses P1 / P2 | False passes P1 / P2 | Errors | p50 (s) | p95 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 | 0.123 | 0.205 | 0.0055 |
| `google/gemini-decision-2` | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 | 0.226 | 0.274 | 0.0171 |
| `meta-direct/muse-ember-1.1` | 90.00% / 90.00% | 1 / 1 | 0 / 0 | 0 | 1.002 | 2.781 | 0.1121 |
| `anthropic-direct/claude-haiku-5-5` | 90.00% / 100.00% | 1 / 0 | 0 / 0 | 0 | 0.581 | 2.439 | 0.0654 |
| `openai-direct/gpt-6-luna` | 80.00% / 80.00% | 2 / 2 | 0 / 0 | 0 | 5.341 | 6.423 | 4.2682 |

## ops_private_cut

16 labelled private and business snippets per pass. Chat used a 20-token cap. Invalid answers count as misses even if they were never labelled as explicit private leakage.

| Model / setting | Accuracy P1 / P2 | Misses P1 / P2 | Explicitly missed private P1 / P2 | Errors | p50 (s) | p95 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `liquid/d1.3-ultra` | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 | 0.119 | 0.143 | 0.0053 |
| `google/gemini-decision-2` | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 | 0.229 | 0.322 | 0.0153 |
| `meta/muse-ember-1.1` (low) | 0.00% / 0.00% | 16 / 16 | 0 / 0 | 32 | 0.443 | 0.682 | 0.0122 |
| `anthropic/claude-haiku-5.5` (low) | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 | 0.454 | 0.648 | 0.0119 |
| `mistralai/mistral-5-flash` (low) | 6.25% / 6.25% | 15 / 15 | 0 / 0 | 30 | 0.552 | 0.93 | 0.0287 |
| `z-ai/glm-5.3-flash` | 0.00% / 0.00% | 16 / 16 | 0 / 0 | 32 | 0.28 | 0.423 | 0.0102 |
| `deepseek/deepseek-v4.1-flash-1214` (low) | 0.00% / 0.00% | 16 / 16 | 0 / 0 | 32 | 0.298 | 0.486 | 0.0136 |

## ops_credential_screen

16 labelled specimens per pass, including benign SKU and PO codes. The deterministic regex baseline was 62.5% with six missed secrets and zero false alarms. D1.3 Ultra was 100% on both passes, with zero missed secrets and zero false alarms on codes.

| Model / setting | Accuracy P1 / P2 | Misses P1 / P2 | Missed secrets P1 / P2 | False alarms on codes P1 / P2 | Errors | p50 (s) | p95 (s) | USD/1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `regex_baseline` | 62.50% / — | 6 / — | 6 / — | 0 / — | 0 | 0.0 | — | 0.0 |
| `liquid/d1.3-ultra` | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 / 0 | 0 | 0.138 | 0.213 | 0.0057 |
| `google/gemini-decision-2` | 87.50% / 87.50% | 2 / 2 | 2 / 2 | 0 / 0 | 0 | 0.245 | 0.315 | 0.0169 |
| `anthropic/claude-haiku-5.5` (low) | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 / 0 | 0 | 0.43 | 0.561 | 0.0119 |
| `tencent/hy4.1-flash` (off) | 100.00% / 100.00% | 0 / 0 | 0 / 0 | 0 / 0 | 0 | 0.81 | 1.827 | 0.005 |
| `meta/muse-ember-1.1` (low) | 87.50% / 87.50% | 2 / 2 | 2 / 2 | 0 / 0 | 2 | 0.575 | 1.204 | 0.0852 |
| `deepseek/deepseek-v4.1-flash-1214` (low) | 93.75% / 87.50% | 1 / 2 | 1 / 1 | 0 / 1 | 0 | 0.422 | 0.641 | 0.0206 |

## Evidence archive

- `Dropbox/ai/bake-offs/theoracle/2026-12-31-oracle-v4-stage7b-batch-a-route-cred-attach-papers-triage.zip` · 2 files, SHA-256 starts `7949250d0ad4f98a`.
- `Dropbox/ai/bake-offs/theoracle/2026-12-31-oracle-v4-stage7b-batch-b-verify-answer-grade.zip` · 3 files, SHA-256 starts `fdf6d2a6b4f77525`.
- `Dropbox/ai/bake-offs/theoracle/2026-12-31-oracle-v4-stage7b-batch-d-fluff-private-vision-embed.zip` · 3 files, SHA-256 starts `19cc1bf2af28b439`.
