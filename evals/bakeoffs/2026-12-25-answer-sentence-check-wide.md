---
summary: "Eleven models on the answer's sentence check: Muse Ember stays; SubQ Savant ties its score and is the best backup; GLM-5.3 Flash, the present backup, is among the weakest."
kind: decision
status: current
read-when: changing the model, effort or backup of the answer's sentence check
---

# The answer's sentence check, eleven models (2026-12-25)

Tracking issue: [#1920](https://github.com/u2giants/theoracle/issues/1920). Albert named the eleven
models. This replaces the [three-setup test](2026-12-25-answer-sentence-check.md) of the same day.

## Recommendation

- **Keep Muse Ember.** It shares the best score and lets fewer unsupported sentences through than
  the other three leaders (7, against 11, 14 and 17).
- **Best backup: SubQ Savant 1.5**, in place of GLM-5.3 Flash. It has the same score as Ember on a
  separate route (SubQ direct), so it still works when Meta and OpenRouter both fail. Not adopted yet:
  Albert picks models, and the seat changes in POP Admin.
- Qwen3.8 Flash and Hy4 Flash let the fewest through (1 and 4) but refuse 38 and 30 true sentences.
- Qwen3.7 Flash, GPT-6 Luna and both GLM setups let the most through (18 to 27).

The gap between Ember and Savant is within the noise of this sample.

## Sample and truth

The same 260 frozen items as the earlier test: 200 sentences from stored answers and 60 controls (a
sentence with another answer's passage). Two passes, 520 calls per setup.

The replies split on accept or refuse for 64 real sentences. Two AI judges read those blind, without seeing any reply,
strictly: a name, cause or qualifier the passage does not state is not supported. They agreed on 61
(39 supported, 22 not); the other 3 are left out. No human judged. The 136 sentences on which every
reply agreed were not judged, so an error that all models share would not show.

## Models and routes

All at low effort, 16,000 tokens and a JSON reply, with the live prompt; GLM also at its default effort.
Temperature 0 where the model takes it (Savant, Haiku, Luna and Mistral ran without).

| Route | Models |
| --- | --- |
| OpenRouter, hosts that keep no text | `meta/muse-ember-1.1`, `z-ai/glm-5.3-flash`, `mistralai/mistral-5-flash`, `mistralai/mistral-5-nano`, `deepseek/deepseek-v4.1-flash-1214`, `tencent/hy4-flash` |
| OpenRouter, Alibaba (no host without retention) | `qwen/qwen3.7-flash`, `qwen/qwen3.8-flash` |
| SubQ direct | `subq-savant-1.5` |
| Straitly | `gpt-6-luna`, `claude-haiku-5-5` |

The OpenRouter account does not allow Savant, Luna and Haiku; that list was not changed.

## Results

Out of 122 judged calls (61 sentences, two passes). Changed = items of 260 with a different accept or
refuse in the second pass. Empty is out of 520.

| Model | Right | Wrongly accepted | Wrongly refused | Empty | Changed | Median / p95 seconds | Cost per 1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Muse Ember 1.1 | 101 | 7 | 14 | 0 | 5 | 1.0 / 2.4 | $0.21 |
| SubQ Savant 1.5 | 101 | 11 | 10 | 0 | 9 | 1.5 / 3.9 | $0.06 |
| Claude Haiku 5.5 | 96 | 14 | 12 | 0 | 10 | 2.2 / 3.3 | $0.07 |
| Mistral 5 Flash | 93 | 17 | 12 | 0 | 14 | 1.1 / 3.3 | $0.07 |
| DeepSeek V4.1 Flash 1214 | 92 | 8 | 22 | 2 | 17 | 0.9 / 3.0 | $0.05 |
| GPT-6 Luna | 91 | 20 | 11 | 0 | 16 | 3.8 / 8.3 | $0.06 |
| Hy4 Flash | 88 | 4 | 30 | 0 | 10 | 2.6 / 17.3 | $0.12 |
| Mistral 5 Nano | 87 | 12 | 23 | 0 | 12 | 0.8 / 1.6 | $0.04 |
| Qwen3.8 Flash | 83 | 1 | 38 | 0 | 11 | 4.3 / 20.7 | $0.26 |
| GLM-5.3 Flash, low | 78 | 27 | 12 | 10 | 16 | 0.5 / 1.2 | $0.05 |
| GLM-5.3 Flash, default | 77 | 18 | 20 | 15 | 17 | 1.9 / 12.6 | $0.43 |
| Qwen3.7 Flash | 77 | 25 | 20 | 0 | 11 | 7.6 / 16.0 | $0.12 |

No setup accepted a control. Seconds come from a separate run of 65 calls per setup at low load. Cost is
what OpenRouter charged; for Savant, Luna and Haiku it is list price times tokens. Savant refused four calls
for its rate limit under the test's load; they passed on a rerun. The whole test cost about $0.90.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-25-answer-sentence-check-wide.zip`: 13 files, SHA-256 starts
`e95fd0cba300769f`. Holds company text; kept out of this repository.
