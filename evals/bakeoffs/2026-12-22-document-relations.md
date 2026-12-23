---
summary: "Ten models compared on finding connections in uploaded documents: Gemini Decision 2 wins but needs an adapter; Mistral 5 Flash is the best drop-in."
kind: decision
status: current
read-when: choosing or changing the model for the relations stage on uploaded documents, or judging whether a decision or extraction API can replace a chat model there
---

# Connections in uploaded documents (2026-12-22)

**Winner: Gemini Decision 2**, with a confidence cutoff. At the precision of the best chat models it found about half of the known connections, against about a third for them. It cannot be switched on by changing a setting: it needs an adapter and a better way to pick quotes.

**Best drop-in and backup: Mistral 5 Flash.** It had the best score and best quotes of the models that run on today's code. DeepSeek V4.1 Flash 1214 is statistically tied with it at half the cost.

**Follow-up:** a [find-then-label pipeline](2026-12-22-document-relations-pipeline.md) tested the same evening beat every single model here. Prefer it to the choices below.

## Question

Which model should fill the `relations` stage for uploaded documents (sources with no message origin)? The seat was `muse-spark-1.3-contributor`, which the owner has retired. Its provider now returns 404. Albert named the ten candidates on 2026-12-22 because the [November test](company-map-2026-11/2026-11-03-stage-4-relations.md) was too old. This record replaces that result. The email, Teams and ClickUp seat (`relations_messages`) uses a different prompt and was not tested.

## Sample and truth

- **Sample:** 40 passages from 39 of the uploaded sources: 30 from transcripts, 5 text, 4 PDF, 1 image. Of 130 eligible passages, they were taken in order of the MD5 of the passage ID, adding a second passage per source only when needed. Eligible means not chatter, 200 to 8,000 characters, and 3 to 40 known mentions. The November sample could not be reused: its passage IDs came from a clone and its harness was not kept.
- **Prompt:** built by the production functions, with the previous-passage window and existing mentions. Replies went through the production parser and validator, which drops any quote that is not verbatim.
- **Runs:** every passage twice per model.
- **Truth:** all 4,343 distinct connections were graded blind, shuffled and without model names, by Claude Opus 5.6 and Gemini 4 Neon at low reasoning. A connection counts as correct only when both say so. They agreed on correct or not for 84%. No human labels were used.
- **Recall** is relative: the share of the 1,298 entity pairs that the judges approved from any model's output.

## Models and routes

| Model | Route | Setting |
| --- | --- | --- |
| `gemini-decision-2` | Google direct, `v1beta/decisions` | adapter |
| `mistralai/mistral-5-flash` | OpenRouter, pinned `mistral/zdr` | low reasoning |
| `deepseek/deepseek-v4.1-flash-1214` | OpenRouter, pinned `relace/prime` (lowest-cost reliable) | low reasoning |
| `muse-ember-1.1` | Meta direct | low reasoning |
| `subq-savant-1.5` | SubQ direct | low reasoning, default temperature (it rejects 0) |
| `z-ai/glm-5.3-flash` | OpenRouter, pinned `wafer/us` (lowest-cost reliable) | low reasoning |
| `claude-haiku-5-5` | Anthropic direct | provider default |
| `tencent/hy4-flash` | OpenRouter, pinned `featherless/fp8` | reasoning off |
| `gpt-6-luna` | Straitly (direct OpenAI credit was used up) | low reasoning |
| `extract` | ScaleDown direct | adapter |

"Lowest-cost reliable" means the cheapest host with 100% uptime over both the last 30 minutes and the last day. OpenRouter calls denied provider data collection. The OpenRouter account allowlist blocks Decision 2, Savant, Luna and Haiku, so those used direct or Straitly routes. The allowlist was not changed. Every chat model had 8,000 reply tokens and one retry at 16,000, as in production.

A pilot at default reasoning is excluded from the scores. GLM, Hy4 and Mistral spent the whole reply budget on hidden reasoning and often returned nothing. Low reasoning fixed GLM and Mistral. Hy4 ignored it on all four hosts tried and only worked with reasoning off.

**Two models needed adapters, so this compares methods as well as models.**

- **Decision 2** cannot write text. It was asked about every pair of known mentions, then for the type, direction and supporting sentence of each pair scoring at least 0.5. It cannot add missed mentions or write the description that production stores.
- **ScaleDown Extract** got one list per connection type. Its names were matched to known mentions, and 296 quotes that were not verbatim were replaced with the nearest sentence.
- Both adapters included a one-line meaning for each connection type, which the production prompt does not give the chat models. The judges saw the same meanings. This may favor the adapters.

## Results

Ordered by F1. "Unsupported" is the share both judges called unsupported by the text. "Quote" is the share of 120 correct connections whose quote alone shows the claim, according to both judges.

| Model | Precision | Recall | F1 (95% interval) | Unsupported | Quote | Same in both runs | Failed / 80 | p50 / p95 (s) | USD per 1,000 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Gemini Decision 2, no cutoff | 0.57 | 0.75 | 0.65 (0.59–0.71) | 11.2% | 57% | 1.00 | 16 * | 2.3 / 11.3 | 7.69 |
| Mistral 5 Flash | 0.71 | 0.35 | 0.47 (0.44–0.51) | 1.6% | 82% | 0.57 | 0 | 16.0 / 93.0 | 1.95 |
| DeepSeek V4.1 Flash 1214 | 0.70 | 0.34 | 0.46 (0.42–0.50) | 2.1% | 70% | 0.54 | 0 | 19.7 / 74.8 | 0.93 |
| Muse Ember 1.1 | 0.71 | 0.29 | 0.41 (0.37–0.45) | 2.6% | 76% | 0.62 | 0 | 5.9 / 13.1 | 0.92 |
| SubQ Savant 1.5 | 0.71 | 0.29 | 0.41 (0.37–0.46) | 1.8% | 73% | 0.51 | 0 | 50.8 / 179.4 | 2.36 |
| GLM-5.3 Flash | 0.65 | 0.27 | 0.38 (0.34–0.42) | 3.4% | 66% | 0.46 | 0 | 10.7 / 45.8 | 0.50 |
| Claude Haiku 5.5 | 0.67 | 0.22 | 0.33 (0.29–0.37) | 2.8% | 61% | 0.54 | 0 | 8.7 / 18.7 | 1.37 |
| Hy4 Flash | 0.46 | 0.25 | 0.32 (0.28–0.37) | 11.5% | 77% | 0.65 | 0 | 5.0 / 19.4 | 0.13 |
| GPT-6 Luna | 0.59 | 0.21 | 0.31 (0.28–0.36) | 4.1% | 62% | 0.50 | 0 | 10.3 / 37.2 | 0.65 |
| ScaleDown Extract | 0.29 | 0.22 | 0.25 (0.20–0.30) | 26.4% | 53% | 0.47 | 0 | 25.1 / 66.2 | 0.05 |

\* All 16 are second-round calls refused because the Google project was close to its monthly spending cap. They are left out of the Decision 2 row. Counted as misses, its F1 is 0.59, still first. Its first round was complete, with F1 0.66.

Costs are list prices applied to recorded tokens. Latency includes retries.

**Decision 2 with a cutoff.** The cutoff was chosen on half of the passages and scored on the other half, both ways round. Each half chose the same one: pair score at least 0.7 and type confidence at least 0.5.

| Held-out half | Decision 2 precision / recall | Mistral on the same passages |
| --- | --- | --- |
| Second | 0.72 / 0.54 | 0.72 / 0.33 |
| First | 0.77 / 0.50 | 0.70 / 0.39 |

The order at the top does not depend on the judge: Decision 2, Mistral and DeepSeek are first, second and third with either judge alone. Decision 2 led every other model in all 1,000 resamples of the passages. Mistral led DeepSeek in 83%, which is not conclusive.

## Decision

- **Winner:** Gemini Decision 2 with the cutoff above.
- **Backup and best drop-in:** Mistral 5 Flash. Its slow tail (93 seconds at p95) matters little for uploaded documents, which arrive a few at a time. DeepSeek 1214 is the cheaper near-tie.
- **Not chosen:** Ember is the fastest reliable chat model but finds fewer connections. Savant matches Ember at about nine times the wait. GLM, Haiku, Hy4 and Luna find fewer still. Extract gets too many wrong.

Before Decision 2 can be used:

1. Build the adapter in the relations stage, with the cutoff and a source for the stored description.
2. Improve quotes. Even above the cutoff, only 46 of 77 sampled quotes (60%) showed the claim. Having a chat model pick the quote is the obvious option to test.
3. Keep a way to add missed mentions.
4. Give Oracle an approved route: its own Google key with enough monthly allowance, or an allowlist entry. That is the owner's decision.

Mistral needs only a seat change. No production setting was changed by this test.

## Limits

- The same two companies that make Haiku and Decision 2 also make the judges. Requiring both to agree reduces that bias but does not remove it.
- Descriptions were not graded.
- F1 here cannot be compared with the November figures: the sample, prompt settings, judges and pool of answers all differ.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-22-document-relations.zip` holds the harness, frozen sample, raw responses, both pilots, all grades and scores: 16 files, SHA-256 prefix `21a00f03ff6414b5`. Frozen sample SHA-256 prefix `b833e15e90fbe5aa`. It contains company text, so it stays out of this repository.
