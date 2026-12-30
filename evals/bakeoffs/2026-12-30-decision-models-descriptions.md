---
summary: "A decision model that skips needless rewrites of name descriptions costs as much as it saves: rewriting is already cheap."
kind: decision
status: current
read-when: considering a filter in front of the name descriptions, or looking for savings in the resolve stage
---

# Decision models in front of the name descriptions (2026-12-30)

Albert asked for this test and named the models. See also [connections](2026-12-30-decision-models-connections.md) and [private talk](2026-12-30-decision-models-private-talk.md).

## Question

Does the new evidence change or add anything important to the stored description? If not, the rewrite could be skipped.

## Decision

**Recommendation: do not adopt.** No model saves money at a safe setting. Adopting a model is Albert's choice.

- **A rewrite costs about $0.38 per 1,000.** Asking first costs $0.12 to $0.35, because the same quotes are read. Drex must
  skip 33% of rewrites to break even, Gemini 91%.
- **Most of the money is first texts, which no filter can save.** First texts were 14,028 of 22,085 descriptions on
  December 27, 61,126 of 79,137 on December 28 and 38,949 of 42,182 on December 29. The rest, 8,057, 18,011 and 3,233, are
  rewrites: about $3.70 a day on average. First texts are counted by new rows, so a text that was cleared and written again
  counts as a first text. An earlier note counted about 49,000 rewrites on December 28; that conflict is not settled.

Net a day, at the average of 9,767 rewrites:

| Model, skip below | Skipped | Saves | Costs | Net |
| --- | --- | --- | --- | --- |
| Drex, 0.02 | 5% | $0.19 | $1.21 | -$1.02 |
| Drex, 0.05 | 32% | $1.18 | $1.21 | -$0.03 |
| Gemini, 0.05 | 9% | $0.34 | $3.38 | -$3.04 |
| Gemini, 0.1 | 26% | $0.96 | $3.38 | -$2.42 |
| D1.3 Ultra, 0.1 | 7% | $0.27 | $1.34 | -$1.07 |
| D1.3 Ultra, 0.15 | 15% | $0.56 | $1.34 | -$0.78 |
| Snap, 0.02 | 28% | $1.05 | $1.38 | -$0.34 |

## Sample and truth

220 live names with their stored description and the quotes a rewrite would read. Few rewrites were waiting, so most are
names close to their next rewrite; only 3 were due. The judges agreed on 166 of 220; the other 54 were read by hand.
Important change: 75, not important: 145. The many disagreements show that "important" is partly a matter of taste here.
Counts below are calls, two passes.

## Results

| Model | Skip below | Skipped | Important changes lost: first half | second half | Needless rewrites skipped |
| --- | --- | --- | --- | --- | --- |
| Drex Max v2.5 | 0.02 | 5% | 0 of 80 | 0 of 70 | 22 of 290 |
| Drex Max v2.5 | 0.05 | 32% | 2 of 80 | 10 of 70 | 128 of 290 |
| Drex Max v2.5 | 0.1 | 66% | 28 of 80 | 22 of 70 | 240 of 290 |
| Drex Max v2.5 | 0.15 | 77% | 44 of 80 | 34 of 70 | 260 of 290 |
| Drex Max v2.5 | 0.2 | 84% | 54 of 80 | 46 of 70 | 270 of 290 |
| Drex Max v2.5 | 0.5 | 99% | 76 of 80 | 68 of 70 | 290 of 290 |
| Gemini Decision 2 | 0.02 | 1% | 0 of 80 | 0 of 70 | 6 of 290 |
| Gemini Decision 2 | 0.05 | 9% | 0 of 80 | 0 of 70 | 40 of 290 |
| Gemini Decision 2 | 0.1 | 26% | 2 of 80 | 4 of 70 | 108 of 290 |
| Gemini Decision 2 | 0.15 | 37% | 12 of 80 | 8 of 70 | 144 of 290 |
| Gemini Decision 2 | 0.2 | 47% | 16 of 80 | 16 of 70 | 176 of 290 |
| Gemini Decision 2 | 0.5 | 75% | 36 of 80 | 34 of 70 | 260 of 290 |
| D1.3 Ultra | 0.02 | 0% | 0 of 80 | 0 of 70 | 0 of 289 |
| D1.3 Ultra | 0.05 | 1% | 0 of 80 | 0 of 70 | 4 of 289 |
| D1.3 Ultra | 0.1 | 7% | 0 of 80 | 0 of 70 | 32 of 289 |
| D1.3 Ultra | 0.15 | 15% | 0 of 80 | 6 of 70 | 60 of 289 |
| D1.3 Ultra | 0.2 | 27% | 2 of 80 | 6 of 70 | 111 of 289 |
| D1.3 Ultra | 0.5 | 76% | 39 of 80 | 28 of 70 | 268 of 289 |
| SubQ Snap 1.3 | 0.02 | 28% | 4 of 80 | 6 of 70 | 114 of 290 |
| SubQ Snap 1.3 | 0.05 | 44% | 16 of 80 | 9 of 70 | 169 of 290 |
| SubQ Snap 1.3 | 0.1 | 55% | 19 of 80 | 16 of 70 | 208 of 290 |
| SubQ Snap 1.3 | 0.15 | 66% | 22 of 80 | 24 of 70 | 245 of 290 |
| SubQ Snap 1.3 | 0.2 | 72% | 26 of 80 | 26 of 70 | 263 of 290 |
| SubQ Snap 1.3 | 0.5 | 86% | 53 of 80 | 46 of 70 | 281 of 290 |

| Model | Calls | Same answer in both passes (within 0.02) | Median / p95 seconds | Cost per 1,000 | Failed calls, all asked again |
| --- | --- | --- | --- | --- | --- |
| Drex Max v2.5 | 440 | 220 of 220 | 0.4 / 1.3 | $0.124 | 8 |
| Gemini Decision 2 | 440 | 220 of 220 | 0.1 / 0.4 | $0.346 | 0 |
| D1.3 Ultra | 439 | 212 of 220 | 0.2 / 1.1 | $0.137 | 0 |
| SubQ Snap 1.3 | 440 | 205 of 220 | 0.2 / 0.4 | $0.142 | 0 |

## Models and routes

`drex-max-v2.5` (Nace), `gemini-decision-2` (Google direct), `liquid/d1.3-ultra` (OpenRouter), `subq-snap-1.3` (SubQ), two
passes each. Today's model: Muse Ember 1.1 (`meta/muse-ember-1.1`), low effort. Blind judges: `qwen/qwen3.7-plus` and
`deepseek/deepseek-v4.1-flash-1214`, both through OpenRouter with data collection denied. Their disagreements were read by
hand by the AI session, not by a person. All three tests together cost $3.57.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-30-decision-models-costly-jobs.zip`: 48 files, SHA-256 starts `fe0d7734c8ea7ce0`.
It holds all three tests of this day. It contains company text and stays out of this repository; cases that may hold a
password have their text left out.
