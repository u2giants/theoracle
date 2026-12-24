---
summary: "General image-reading bake-off results, metrics, generated fixtures, and answer keys."
kind: archive
status: done
read-when: comparing or retesting the general image reader
---

# Oracle image-reading bake-off

December 10, 2026 (New York). The incumbent comparator is Sonnet 5.5 low.
Each available setting received the same inputs for its eligible tier. The real cohort included 88 Oracle attachments (48 Raster image, 32 PDF page, 8 Illustrator). The first control cohort included 64 images (32 Directed diagram, 21 Table or form, 11 Package label). A separate dense holdout used 24 controlled images.
The scorecard covers 2,464 comparisons from 2,764 request outcomes, including route repeats. Metered gateway inference cost was $8.780. The estimated Meta-direct control cost was $0.166. Access probes and unreported provider costs are excluded.

Highest observed real-attachment text recall, rounded to one decimal place, was 94.0% for Gemini 3.7 Flash, Gemini 3.8 Flash.
Highest dense-arrow F1 was 100.0% for Sonnet 5.5 low, Muse Ember 1.1 medium, Muse Spark 1.3 Contributor.

## Real Oracle attachments

| Setting | Files | Usable JSON | Reference text recall | Recall on usable output | p50 / p95 seconds | Metered $ per 1,000 | Recall vs Sonnet, pp (95% paired interval) |
|---|---:|---:|---:|---:|---:|---:|---|
| 6-Luna low | 88 | 100.0% | 92.6% | 92.6% | 4.4 / 7.5 | $0.50 | -0.7 [-1.5, +0.1] (n=88) |
| 6-Luna medium | 88 | 100.0% | 92.4% | 92.4% | 7.6 / 13.3 | $0.72 | -0.8 [-1.9, +0.1] (n=88) |
| Haiku 5.5 low | 88 | 97.7% | 90.5% | 92.6% | 2.4 / 4.9 | $0.47 | -2.7 [-6.1, +0.0] (n=88) |
| Haiku 5.5 medium | 88 | 98.9% | 92.3% | 93.4% | 2.9 / 6.8 | $0.52 | -0.9 [-3.6, +0.8] (n=88) |
| Sonnet 5.5 low | 88 | 100.0% | 93.2% | 93.2% | 3.3 / 6.1 | $8.76 | reference |
| Muse Ember 1.1 low | 88 | 89.8% | 84.4% | 94.0% | 4.0 / 7.3 | $0.00 | -8.8 [-14.9, -3.3] (n=88) |
| Muse Ember 1.1 medium | 88 | 90.9% | 85.3% | 93.9% | 4.3 / 7.9 | $0.00 | -7.9 [-13.6, -2.9] (n=88) |
| DeepSeek V4.1 Flash 1017 | 88 | 95.5% | 86.8% | 91.0% | 15.7 / 85.2 | $2.66 | -6.4 [-11.0, -2.7] (n=88) |
| GLM 5.3 Flash | 88 | 98.9% | 90.3% | 91.4% | 4.6 / 31.3 | $1.11 | -2.9 [-5.6, -0.9] (n=88) |
| Muse Spark 1.3 Contributor | 0 | — | — | — | — | — | — |
| Qwen3.7 Flash | 0 | — | — | — | — | — | — |
| Qwen3.7 Plus | 0 | — | — | — | — | — | — |
| Qwen3.8 Flash | 88 | 100.0% | 93.8% | 93.8% | 12.6 / 42.8 | $0.65 | +0.5 [-0.1, +1.2] (n=88) |
| Qwen3.8 Max | 0 | — | — | — | — | — | — |
| Gemini 3.7 Flash | 88 | 100.0% | 94.0% | 94.0% | 5.3 / 9.9 | $3.79 | +0.8 [-0.2, +2.0] (n=88) |
| Gemini 3.8 Flash | 88 | 100.0% | 94.0% | 94.0% | 7.9 / 22.8 | $5.13 | +0.8 [-0.2, +1.8] (n=88) |

## Controlled images with explicit answers

| Setting | Images | Usable JSON | Reference text recall | Arrow precision / recall | Wrong arrows | Tables with all rows correct (of 21) | p50 / p95 seconds | Metered $ per 1,000 | Recall vs Sonnet, pp (95% paired interval) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 6-Luna low | 64 | 100.0% | 100.0% | 100.0% / 100.0% | 0 | 95.2% | 3.6 / 5.6 | $0.45 | +0.0 [+0.0, +0.0] (n=64) |
| 6-Luna medium | 64 | 100.0% | 100.0% | 100.0% / 100.0% | 0 | 71.4% | 3.6 / 6.7 | $0.47 | +0.0 [+0.0, +0.0] (n=64) |
| Haiku 5.5 low | 64 | 100.0% | 100.0% | 100.0% / 100.0% | 0 | 100.0% | 1.9 / 3.0 | $0.42 | +0.0 [+0.0, +0.0] (n=64) |
| Haiku 5.5 medium | 64 | 100.0% | 100.0% | 100.0% / 100.0% | 0 | 100.0% | 2.0 / 4.5 | $0.44 | +0.0 [+0.0, +0.0] (n=64) |
| Sonnet 5.5 low | 64 | 100.0% | 100.0% | 100.0% / 100.0% | 0 | 100.0% | 2.7 / 4.1 | $8.17 | reference |
| Muse Ember 1.1 low | 64 | 100.0% | 100.0% | 100.0% / 100.0% | 0 | 90.5% | 2.7 / 6.4 | $0.63 est. | +0.0 [+0.0, +0.0] (n=64) |
| Muse Ember 1.1 medium | 64 | 100.0% | 100.0% | 100.0% / 100.0% | 0 | 100.0% | 3.6 / 6.8 | $0.74 est. | +0.0 [+0.0, +0.0] (n=64) |
| DeepSeek V4.1 Flash 1017 | 64 | 100.0% | 100.0% | 100.0% / 100.0% | 0 | 90.5% | 5.7 / 17.9 | $0.72 | +0.0 [+0.0, +0.0] (n=64) |
| GLM 5.3 Flash | 64 | 100.0% | 100.0% | 100.0% / 99.1% | 0 | 85.7% | 2.3 / 7.0 | $0.54 | +0.0 [+0.0, +0.0] (n=64) |
| Muse Spark 1.3 Contributor | 64 | 100.0% | 100.0% | 100.0% / 100.0% | 0 | 100.0% | 7.8 / 18.9 | $0.51 | +0.0 [+0.0, +0.0] (n=64) |
| Qwen3.7 Flash | 64 | 100.0% | 100.0% | 100.0% / 100.0% | 0 | 100.0% | 12.2 / 22.1 | $0.29 | +0.0 [+0.0, +0.0] (n=64) |
| Qwen3.7 Plus | 64 | 100.0% | 100.0% | 100.0% / 99.6% | 0 | 85.7% | 32.7 / 60.6 | $2.19 | +0.0 [+0.0, +0.0] (n=64) |
| Qwen3.8 Flash | 64 | 100.0% | 100.0% | 99.6% / 99.1% | 1 | 23.8% | 14.2 / 31.0 | $0.61 | +0.0 [+0.0, +0.0] (n=64) |
| Qwen3.8 Max | 64 | 100.0% | 100.0% | 100.0% / 100.0% | 0 | 0.0% | 12.8 / 32.0 | $8.06 | +0.0 [+0.0, +0.0] (n=64) |
| Gemini 3.7 Flash | 64 | 100.0% | 100.0% | 99.1% / 99.1% | 2 | 100.0% | 5.4 / 10.5 | $3.76 | +0.0 [+0.0, +0.0] (n=64) |
| Gemini 3.8 Flash | 64 | 100.0% | 100.0% | 100.0% / 100.0% | 0 | 85.7% | 7.9 / 25.9 | $4.56 | +0.0 [+0.0, +0.0] (n=64) |

## Dense holdout

The first controls reached a ceiling for the leading models. This additional set of 20 crossed-arrow diagrams and four dense tables was scored separately using the same prompt and candidates.

| Setting | Images | Usable JSON | Reference text recall | Arrow precision / recall | Wrong arrows | Tables with all rows correct (of 4) | p50 / p95 seconds | Metered $ per 1,000 | Diagram F1 vs Sonnet, pp (95% paired interval) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 6-Luna low | 24 | 100.0% | 100.0% | 97.7% / 98.1% | 12 | 100.0% | 9.8 / 12.3 | $1.08 | -2.1 [-3.4, -0.8] |
| 6-Luna medium | 24 | 100.0% | 100.0% | 98.7% / 99.2% | 7 | 100.0% | 15.9 / 20.4 | $1.48 | -1.0 [-2.1, -0.3] |
| Haiku 5.5 low | 24 | 100.0% | 100.0% | 94.1% / 97.7% | 32 | 100.0% | 5.3 / 10.0 | $1.15 | -3.9 [-5.5, -2.5] |
| Haiku 5.5 medium | 24 | 100.0% | 100.0% | 99.8% / 99.8% | 1 | 100.0% | 8.9 / 11.2 | $1.50 | -0.2 [-0.5, +0.0] |
| Sonnet 5.5 low | 24 | 100.0% | 100.0% | 100.0% / 100.0% | 0 | 100.0% | 6.5 / 7.4 | $17.68 | reference |
| Muse Ember 1.1 low | 24 | 100.0% | 100.0% | 99.8% / 100.0% | 1 | 75.0% | 7.1 / 13.2 | $1.42 est. | -0.1 [-0.3, +0.0] |
| Muse Ember 1.1 medium | 24 | 100.0% | 100.0% | 100.0% / 100.0% | 0 | 100.0% | 10.2 / 19.9 | $1.83 est. | +0.0 [+0.0, +0.0] |
| DeepSeek V4.1 Flash 1017 | 24 | 20.8% | 20.8% | 88.0% / 4.2% | 3 | 100.0% | 110.6 / 179.7 | $9.05 | -95.6 [-100.0, -86.8] |
| GLM 5.3 Flash | 24 | 50.0% | 50.0% | 95.5% / 36.6% | 9 | 100.0% | 75.6 / 161.1 | $7.23 | -62.2 [-81.5, -42.2] |
| Muse Spark 1.3 Contributor | 24 | 100.0% | 100.0% | 100.0% / 100.0% | 0 | 100.0% | 18.0 / 29.0 | $1.01 | +0.0 [+0.0, +0.0] |
| Qwen3.7 Flash | 24 | 100.0% | 100.0% | 91.9% / 93.0% | 43 | 100.0% | 34.6 / 46.0 | $0.87 | -7.6 [-8.8, -6.3] |
| Qwen3.7 Plus | 24 | 100.0% | 100.0% | 95.4% / 93.9% | 24 | 50.0% | 110.9 / 249.0 | $7.77 | -5.4 [-7.6, -3.5] |
| Qwen3.8 Flash | 24 | 87.5% | 86.9% | 95.0% / 79.9% | 22 | 50.0% | 67.3 / 256.3 | $2.65 | -19.6 [-34.9, -6.2] |
| Qwen3.8 Max | 24 | 79.2% | 79.2% | 100.0% / 75.3% | 0 | 0.0% | 204.7 / 357.2 | $66.82 | -25.1 [-45.1, -10.0] |
| Gemini 3.7 Flash | 24 | 100.0% | 100.0% | 95.6% / 94.5% | 23 | 100.0% | 21.9 / 61.7 | $18.11 | -4.9 [-6.6, -3.3] |
| Gemini 3.8 Flash | 24 | 62.5% | 62.5% | 97.5% / 52.6% | 7 | 100.0% | 116.4 / 343.8 | $57.17 | -46.4 [-66.5, -26.6] |

## Real-image text recall by file type

| Setting | Raster | PDF | Illustrator |
|---|---:|---:|---:|
| 6-Luna low | 90.8% | 95.4% | 91.9% |
| 6-Luna medium | 90.0% | 95.7% | 93.7% |
| Haiku 5.5 low | 90.2% | 89.8% | 95.4% |
| Haiku 5.5 medium | 91.2% | 93.3% | 95.4% |
| Sonnet 5.5 low | 90.8% | 96.4% | 95.4% |
| Muse Ember 1.1 low | 84.2% | 88.7% | 68.7% |
| Muse Ember 1.1 medium | 81.9% | 94.7% | 68.7% |
| DeepSeek V4.1 Flash 1017 | 89.5% | 82.9% | 86.4% |
| GLM 5.3 Flash | 88.3% | 96.1% | 79.1% |
| Muse Spark 1.3 Contributor | — | — | — |
| Qwen3.7 Flash | — | — | — |
| Qwen3.7 Plus | — | — | — |
| Qwen3.8 Flash | 91.6% | 97.1% | 93.7% |
| Qwen3.8 Max | — | — | — |
| Gemini 3.7 Flash | 91.5% | 97.4% | 95.4% |
| Gemini 3.8 Flash | 91.5% | 97.4% | 95.4% |

## Other controlled-image errors

| Setting | Unsupported product or lot codes | Unsupported flowchart node labels | Diagram text recall | Table/form text recall | Package label text recall |
|---|---:|---:|---:|---:|---:|
| 6-Luna low | 0 | 0 | 100.0% | 100.0% | 100.0% |
| 6-Luna medium | 0 | 0 | 100.0% | 100.0% | 100.0% |
| Haiku 5.5 low | 0 | 0 | 100.0% | 100.0% | 100.0% |
| Haiku 5.5 medium | 0 | 0 | 100.0% | 100.0% | 100.0% |
| Sonnet 5.5 low | 0 | 0 | 100.0% | 100.0% | 100.0% |
| Muse Ember 1.1 low | 0 | 0 | 100.0% | 100.0% | 100.0% |
| Muse Ember 1.1 medium | 0 | 0 | 100.0% | 100.0% | 100.0% |
| DeepSeek V4.1 Flash 1017 | 0 | 0 | 100.0% | 100.0% | 100.0% |
| GLM 5.3 Flash | 0 | 0 | 100.0% | 100.0% | 100.0% |
| Muse Spark 1.3 Contributor | 0 | 0 | 100.0% | 100.0% | 100.0% |
| Qwen3.7 Flash | 0 | 0 | 100.0% | 100.0% | 100.0% |
| Qwen3.7 Plus | 0 | 0 | 100.0% | 100.0% | 100.0% |
| Qwen3.8 Flash | 0 | 0 | 100.0% | 100.0% | 100.0% |
| Qwen3.8 Max | 0 | 0 | 100.0% | 100.0% | 100.0% |
| Gemini 3.7 Flash | 0 | 5 | 100.0% | 100.0% | 100.0% |
| Gemini 3.8 Flash | 0 | 1 | 100.0% | 100.0% | 100.0% |

## First-pass gateway delivery issues

| Setting | Rate limits | Capped real / control / dense | Other failures or unusable replies |
|---|---:|---:|---:|
| Haiku 5.5 low | 0 | 0 / 0 / 0 | 2 |
| Haiku 5.5 medium | 0 | 0 / 0 / 0 | 2 |
| Muse Ember 1.1 low | 45 | 0 / 0 / 0 | 1 |
| Muse Ember 1.1 medium | 41 | 0 / 0 / 0 | 0 |
| DeepSeek V4.1 Flash 1017 | 0 | 14 / 0 / 19 | 3 |
| GLM 5.3 Flash | 0 | 0 / 0 / 15 | 5 |
| Qwen3.7 Flash | 0 | 0 / 0 / 1 | 0 |
| Qwen3.7 Plus | 0 | 0 / 0 / 6 | 0 |
| Qwen3.8 Flash | 15 | 1 / 0 / 4 | 0 |
| Qwen3.8 Max | 0 | 0 / 0 / 6 | 7 |
| Gemini 3.7 Flash | 0 | 0 / 0 / 2 | 0 |
| Gemini 3.8 Flash | 0 | 1 / 0 / 14 | 0 |

## Coverage and methodology

- The benchmark used Oracle's production transcription prompt and identical normalized JPEG inputs per image, with the long edge capped at 1,750 pixels. The measured results apply to this capped input size.
- Actual attachments were selected deterministically from workspace-visible ClickUp sources and checked against their stored hashes. One page per source was retained. The cohort favors files with at least three high-confidence, locally extracted text anchors. A visual audit checked 12 sampled anchors (four per source type). Eleven were correct after accounting for spacing and punctuation. The one misread symbol was corrected before scoring. Other OCR reference errors may remain. On real attachments, the measured quality criterion is text-anchor recall.
- Controlled images have known text, table row membership, and directed diagram links. Wrong arrows include reversed, invented, and unanchored links. Arrow precision and recall are pooled across controls. Exact table rows require the cell text to occur on a common output line. Normalized labels ignore case, whitespace and punctuation.
- Every attempted image counts toward quality. Provider failures and unusable answers receive zero overall recall. The conditional column evaluates usable responses only, so its denominator varies when delivery failed. Latency uses completed provider calls and sums call time when a capped or unusable reply was retried. The first call used an 8,192-token ceiling. Output capped at that ceiling received a 16,384-token rescue request. The first-pass table keeps the original failure counts visible. Prices use reported charges where available. The Meta-direct estimate uses reported tokens at $0.10/M input and $0.50/M output.
- The paired intervals resample images within each file group with a fixed seed. The seed, resample count and interval construction were not recorded here, so the point estimates can be recomputed from the scores but the interval endpoints cannot be reproduced exactly. Dense-diagram intervals compare each image’s harmonic mean of arrow precision and recall. They describe per-model uncertainty without multiplicity adjustment. Generated variants share templates, so the controlled intervals may be optimistic. Close comparisons remain uncertain.
- During this historical run, protected requests used OpenRouter’s then-selected retention controls. This records the test conditions. Albert later removed that preference. Models that lacked a working privacy-approved route received controlled images only. The two Ember control rows use the complete Meta-direct control repeat after the gateway's free route rate-limited. Their real-attachment rows use the ZDR gateway.
- Qwen3.8 Max refers to the standard 0902 release. Candidates without a requested effort used their routed default. The specified low and medium settings were passed per request. Sampling temperature was left at the provider default. Latency and cost reflect the routes tested.

| Setting | Exact model identifier | Reasoning | Test routes | Actual providers seen | Final response outcomes |
|---|---|---|---|---|---|
| 6-Luna low | `openai/gpt-6-luna` | low | real and controlled | OpenAI | ok=176 |
| 6-Luna medium | `openai/gpt-6-luna` | medium | real and controlled | OpenAI | ok=176 |
| Haiku 5.5 low | `anthropic/claude-haiku-5.5` | low | real and controlled | Amazon Bedrock, Google | ok=176 |
| Haiku 5.5 medium | `anthropic/claude-haiku-5.5` | medium | real and controlled | Amazon Bedrock, Google | ok=176 |
| Sonnet 5.5 low | `anthropic/claude-sonnet-5.5` | low | real and controlled | Amazon Bedrock | ok=176 |
| Muse Ember 1.1 low | OpenRouter: `meta/muse-ember-1.1:free`; Meta direct: `muse-ember-1.1` | low | real and controlled | Google, Meta direct | 429=9, ok=167 |
| Muse Ember 1.1 medium | OpenRouter: `meta/muse-ember-1.1:free`; Meta direct: `muse-ember-1.1` | medium | real and controlled | Google, Meta direct | 429=8, ok=168 |
| DeepSeek V4.1 Flash 1017 | `deepseek/deepseek-v4.1-flash-1017` | default | real and controlled | Cloudflare, Cohere, DeepInfra, DigitalOcean, Fireworks, InferenceNet, Ionstream, Makora, ModelRun, Morph, Nebius, Pearl Research, PrimaLabs, PrimeIntellect, Reka, Relace, River, Together, Venice, Wafer | ok=176 |
| GLM 5.3 Flash | `z-ai/glm-5.3-flash` | default | real and controlled | Cohere, CoreWeave, Crusoe, DeepInfra, Doubleword, Fireworks, Makora, Mistral, Modal, Particle AI, Reka, River, Together, Wafer | ok=176 |
| Muse Spark 1.3 Contributor | `meta/muse-spark-1.3-contributor` | default | controlled only (private: no_route) | Meta | ok=88 |
| Qwen3.7 Flash | `qwen/qwen3.7-flash` | default | controlled only (private: no_route) | Alibaba | ok=88 |
| Qwen3.7 Plus | `qwen/qwen3.7-plus` | default | controlled only (private: no_route) | Alibaba | ok=88 |
| Qwen3.8 Flash | `qwen/qwen3.8-flash` | default | real and controlled | Featherless | 429=3, ok=173 |
| Qwen3.8 Max | `qwen/qwen3.8-max-0902` | default | controlled only (private: no_route) | Alibaba | ok=88 |
| Gemini 3.7 Flash | `google/gemini-3.7-flash` | default | real and controlled | Google | ok=176 |
| Gemini 3.8 Flash | `google/gemini-3.8-flash` | default | real and controlled | Google | ok=176 |

Model-input and privacy references: [OpenRouter model catalog](https://openrouter.ai/api/v1/models) · [Muse Ember 1.1](https://openrouter.ai/meta/muse-ember-1.1:free).

## Test data

The [synthetic inputs and answer key](synthetic-inputs.zip) contain 88 exact generated image files and their SHA-256 checks. The [scores](synthetic-scores.csv) contain 1,408 synthetic comparisons. Real attachment inputs, labels and model responses stay private. Only their aggregate counts and scores appear here. For workflow routing, see the [separate workflow benchmark](../workflow-diagrams-2026-12-10/results.md).
