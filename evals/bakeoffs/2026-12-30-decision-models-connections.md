---
summary: "Skipping message threads without a connection saves about nothing: they are 15% of threads and already cost a sixth of the others."
kind: decision
status: current
read-when: considering a filter in front of the relations_messages stage
---

# Decision models in front of the connections in messages (2026-12-30)

Albert asked for this test and named the models. See also [descriptions](2026-12-30-decision-models-descriptions.md) and [private talk](2026-12-30-decision-models-private-talk.md).

## Question

Does this message thread contain any connection worth storing? If not, the three reading steps could be skipped.

## Decision

**Recommendation: do not adopt.** The models are good at it, but there is almost nothing to save. Adopting a model is
Albert's choice.

- 52 of 341 threads read on December 27 to 29 (15%) stored nothing.
- An empty thread costs $0.00065, a thread with a connection $0.0042 (30 of each, run again through today's three steps).
  Empty threads are short, and the third step does not run when nothing was found.
- At about 488 threads a day, skipping every empty one saves about $0.05 a day. Asking costs $0.03 to $0.07. Net: between
  -$0.02 and +$0.02 a day.
- The rest of this stage's daily cost ($6.61, $4.72 and $3.20 on December 27 to 29) includes finding decisions, which this
  test does not cover.

## Sample and truth

222 threads: all 52 that stored nothing and 170 of the 289 that stored something, weighted back to their real share. The
judges agreed on 211 of 222; the other 11 were read by hand. With a connection: 166, without: 56. Counts below are calls,
two passes.

## Results

| Model | Skip below | Skipped | Threads with a connection lost: first half | second half | Empty threads skipped |
| --- | --- | --- | --- | --- | --- |
| Drex Max v2.5 | 0.02 | 5% | 0 of 158 | 0 of 174 | 32 of 112 |
| Drex Max v2.5 | 0.05 | 12% | 0 of 158 | 2 of 174 | 78 of 112 |
| Drex Max v2.5 | 0.1 | 15% | 0 of 158 | 2 of 174 | 96 of 112 |
| Drex Max v2.5 | 0.2 | 19% | 4 of 158 | 6 of 174 | 108 of 112 |
| Drex Max v2.5 | 0.3 | 20% | 6 of 158 | 8 of 174 | 108 of 112 |
| Drex Max v2.5 | 0.5 | 23% | 8 of 158 | 18 of 174 | 110 of 112 |
| Drex Max v2.5 | 0.7 | 28% | 18 of 158 | 26 of 174 | 112 of 112 |
| Gemini Decision 2 | 0.02 | 1% | 0 of 158 | 0 of 174 | 6 of 112 |
| Gemini Decision 2 | 0.05 | 7% | 0 of 158 | 0 of 174 | 44 of 112 |
| Gemini Decision 2 | 0.1 | 11% | 0 of 158 | 0 of 174 | 74 of 112 |
| Gemini Decision 2 | 0.2 | 13% | 2 of 158 | 0 of 174 | 86 of 112 |
| Gemini Decision 2 | 0.3 | 14% | 2 of 158 | 0 of 174 | 92 of 112 |
| Gemini Decision 2 | 0.5 | 15% | 2 of 158 | 0 of 174 | 98 of 112 |
| Gemini Decision 2 | 0.7 | 18% | 4 of 158 | 4 of 174 | 106 of 112 |
| D1.3 Ultra | 0.02 | 4% | 0 of 158 | 0 of 174 | 26 of 110 |
| D1.3 Ultra | 0.05 | 9% | 0 of 158 | 0 of 174 | 64 of 110 |
| D1.3 Ultra | 0.1 | 14% | 2 of 158 | 2 of 174 | 87 of 110 |
| D1.3 Ultra | 0.2 | 16% | 4 of 158 | 2 of 174 | 96 of 110 |
| D1.3 Ultra | 0.3 | 20% | 10 of 158 | 6 of 174 | 102 of 110 |
| D1.3 Ultra | 0.5 | 29% | 21 of 158 | 28 of 174 | 110 of 110 |
| D1.3 Ultra | 0.7 | 60% | 79 of 158 | 92 of 174 | 110 of 110 |
| SubQ Snap 1.3 | 0.02 | 11% | 0 of 157 | 0 of 174 | 72 of 112 |
| SubQ Snap 1.3 | 0.05 | 12% | 0 of 157 | 0 of 174 | 80 of 112 |
| SubQ Snap 1.3 | 0.1 | 14% | 2 of 157 | 0 of 174 | 94 of 112 |
| SubQ Snap 1.3 | 0.2 | 15% | 2 of 157 | 0 of 174 | 96 of 112 |
| SubQ Snap 1.3 | 0.3 | 16% | 2 of 157 | 0 of 174 | 104 of 112 |
| SubQ Snap 1.3 | 0.5 | 16% | 2 of 157 | 0 of 174 | 106 of 112 |
| SubQ Snap 1.3 | 0.7 | 17% | 2 of 157 | 2 of 174 | 106 of 112 |

| Model | Calls | Same answer in both passes (within 0.02) | Median / p95 seconds | Cost per 1,000 | Failed calls, all asked again |
| --- | --- | --- | --- | --- | --- |
| Drex Max v2.5 | 444 | 221 of 222 | 0.3 / 0.5 | $0.052 | 8 |
| Gemini Decision 2 | 444 | 222 of 222 | 0.1 / 0.2 | $0.146 | 0 |
| D1.3 Ultra | 442 | 206 of 222 | 0.2 / 0.4 | $0.056 | 0 |
| SubQ Snap 1.3 | 443 | 217 of 222 | 0.2 / 0.2 | $0.059 | 0 |

## Models and routes

`drex-max-v2.5` (Nace), `gemini-decision-2` (Google direct), `liquid/d1.3-ultra` (OpenRouter), `subq-snap-1.3` (SubQ), two
passes each. Today's model: Muse Ember 1.1 (`meta/muse-ember-1.1`), low effort. Blind judges: `qwen/qwen3.7-plus` and
`deepseek/deepseek-v4.1-flash-1214`, both through OpenRouter with data collection denied. Their disagreements were read by
hand by the AI session, not by a person. All three tests together cost $3.57.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-30-decision-models-costly-jobs.zip`: 48 files, SHA-256 starts `fe0d7734c8ea7ce0`.
It holds all three tests of this day. It contains company text and stays out of this repository; cases that may hold a
password have their text left out.
