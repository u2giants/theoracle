---
summary: "Muse Ember 1.1 against DeepSeek V4.1 Flash 1214 on name matching, descriptions and the answer check. DeepSeek at fp8 wins matching; Ember keeps the other two."
kind: decision
status: current
read-when: changing the model for name matching, name descriptions or the answer's sentence check
---

# Ember against DeepSeek 1214 on three jobs (2026-12-30)

Albert asked for this test because DeepSeek 1214 is listed at about half Ember's price on some hosts.

## Decision

- **Name matching: DeepSeek 1214 on fp8 hosts is better and 39% cheaper.** Adopted by Albert on
  2026-12-30 (Q208 A), in its own seat, `resolve_match`. [Decision models](2026-12-30-decision-models-matching.md) came after.
- **Descriptions: keep Ember.** DeepSeek left out the English or Chinese copy, or used the wrong language, in 9 of 40.
- **Answer check: keep Ember.** It got 104 of 122 right, against 93 and 90.
- **Do not use the half-price hosts (PrimaLabs, ModelRun; 4-bit).** They were worst or tied for worst on all three jobs.

At about 39,000 matching calls a day the switch would save about $4 a day (estimate from the costs below).

## Sample and truth

- **Matching:** 240 random names judged in production in the last day, shared sources only, with the live prompt and today's
  candidates. All replies agreed on 199. Two AI judges read the 41 splits blind, and 30 of the agreed ones; they
  agreed on 70 of 71 and disputed none of the 30. The scores cover the 40 splits they agreed on.
- **Descriptions:** 80 names described in the last day. Two AI judges scored the first-pass text of 40, blind and shuffled.
- **Answer check:** the 260 frozen items and truth of the [December 25 test](2026-12-25-answer-sentence-check-wide.md).
  Ten items split for the first time; adding the nine the judges agreed on does not change the order.

No human judged. An error every setup shares would show only if it fell among the 30 agreed names that were read.

## Models and routes

OpenRouter, hosts that keep no text, low effort, temperature 0, 16,000 tokens, JSON reply, two passes.
Production sends Ember to Meta direct; this test used Google and Azure hosts through OpenRouter.

| Setup | Model | Hosts | Price per million, in / out |
| --- | --- | --- | --- |
| Ember | `meta/muse-ember-1.1` | Google, Azure | $0.07 / $0.35 |
| DeepSeek half price | `deepseek/deepseek-v4.1-flash-1214` | PrimaLabs, ModelRun (4-bit) | $0.028 / $0.15 and $0.035 / $0.22 |
| DeepSeek fp8 | `deepseek/deepseek-v4.1-flash-1214` | Pareto Inference, Doubleword | $0.055 / $0.22 and $0.05 / $0.30 |

OpenRouter's "sort by price" chose hosts with dear input for these long prompts, so the hosts were pinned.

## Results

Matching, 80 judged calls (40 names, two passes). Changed is out of 240, unusable out of 480.

| Setup | Right | Wrongly joined | Missed | Changed | Unusable | Median / p95 seconds | Cost per 1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Ember | 47 | 27 | 6 | 11 | 1 | 1.2 / 2.9 | $0.283 |
| DeepSeek half price | 41 | 33 | 6 | 16 | 0 | 2.5 / 6.7 | $0.111 |
| DeepSeek fp8 | 60 | 19 | 1 | 9 | 0 | 2.7 / 9.5 | $0.173 |

DeepSeek fp8 led Ember by 13 calls (95% interval 1 to 25): better on 16 names, worse on 6.

Descriptions, 40 names. The two judges' counts are shown separately.

| Setup | Quality of 5 | Named best | Unsupported statement | Language fault | Median / p95 seconds | Cost per 1,000 |
| --- | --- | --- | --- | --- | --- | --- |
| Ember | 3.85 | 26, 28 | 12, 5 | 0, 0 | 1.7 / 2.7 | $0.335 |
| DeepSeek half price | 3.24 | 7, 9 | 12, 8 | 19, 19 | 3.8 / 9.1 | $0.114 |
| DeepSeek fp8 | 3.42 | 14, 14 | 11, 3 | 9, 9 | 6.3 / 12.3 | $0.217 |

Answer check, 122 judged calls. Changed is out of 260.

| Setup | Right | Wrongly accepted | Wrongly refused | Changed | Median / p95 seconds | Cost per 1,000 |
| --- | --- | --- | --- | --- | --- | --- |
| Ember | 104 | 6 | 12 | 6 | 1.2 / 2.8 | $0.207 |
| DeepSeek half price | 90 | 20 | 12 | 21 | 2.2 / 5.8 | $0.026 |
| DeepSeek fp8 | 93 | 2 | 27 | 7 | 1.8 / 5.3 | $0.046 |

There were no failed calls. The main run cost $0.52.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-30-ember-deepseek-1214.zip`: 27 files, SHA-256 starts `2a403dd6a1d54a3a`.
Holds company text; kept out of this repository.
