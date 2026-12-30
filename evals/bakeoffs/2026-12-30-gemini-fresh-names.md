---
summary: "Gemini Decision 2 on 300 fresh names, and other ways to ask it. Fewer wrong joins than DeepSeek, more than in the first test; adding up duplicate entries at a 0.9 cutoff cuts them to 2."
kind: decision
status: current
read-when: changing the wording, context or cutoff of name matching
---

# Gemini Decision 2 on fresh names (2026-12-30)

Follows [the first test](2026-12-30-decision-models-matching.md). Albert asked whether the way we ask could reduce
Gemini's misses ([#3071](https://github.com/u2giants/theoracle/issues/3071)).

## Decision

- Proposed, waiting for an answer: clearer wording, the certainty of all listed things added together, join to the
  largest at 0.9. It changes the ruling's 70% (Q215).
- Rejected: longer descriptions with known spellings (more wrong joins than DeepSeek), one yes/no question per
  candidate, and passing unsure names to DeepSeek.

## Sample and truth

- **First sample**, for choosing: 238 judged names of the first test, one pass.
- **Fresh sample**, for proof: 300 live names not in the first sample, frozen before any answer. 298 count; the two
  judges disagreed on 2.
- Two blind AI judges read every join by any setup and 30 names that nobody joined. One of the 30 had a match, so every
  row probably hides a few more misses. On 24 second-round items the judges agreed with each other each time; 12 were
  controls, and 22 of the 24 control answers repeated the first verdict. No human judged.

## Models and routes

`google/gemini-decision-2` through OpenRouter `/api/alpha/decisions`; DeepSeek 1214 on the production fp8 route.
No call failed in the 2,700 calls of the five ways of asking. Total cost about $0.59.

## Results

Wrong joins / misses.

| Setup | First, 238 | Fresh, 298 | Cost per 1,000 | Median / p95 seconds |
| --- | --- | --- | --- | --- |
| DeepSeek 1214 | 10 / 2 | 15 / 5 | $0.173, first test | 1.8 / 7.3 |
| Gemini, 0.7 | 2 / 12 | 8 / 16 | $0.143 | 0.19 / 0.30 |
| Clearer wording, 0.7 | 7 / 11 | 11 / 13 | $0.158 | 0.19 / 0.28 |
| More context, 0.7 | 14 / 4 | 17 / 9 | $0.156 | 0.19 / 0.28 |
| Wording and context, 0.7 | 19 / 2 | 18 / 7 | $0.170 | 0.17 / 0.28 |
| Yes/no per candidate, 0.7 | 7 / 7 | 7 / 18 | $0.162 | 0.19 / 0.30 |
| Gemini, unsure ones to DeepSeek | 4 / 6 | 14 / 9 | about $0.15 | not timed |
| Gemini, added together, 0.9 | 0 / 15 | 2 / 19 | $0.143 | 0.19 / 0.30 |
| **Clearer wording, added together, 0.9** | 1 / 12 | 2 / 16 | $0.158 | 0.19 / 0.28 |
| The row above, plus 0.8 to 0.9 when DeepSeek agrees | 3 / 9 | 3 / 10 | about $0.166 | not timed |
| Clearer wording, added together, a cutoff per kind | 0 / 9 | 2 / 13 | $0.158 | 0.19 / 0.28 |

Added together: when the map holds one thing twice, Gemini splits its certainty between the two entries.

## Limits

- The counts are small; 2 against 3 wrong joins is no difference.
- Many combinations were scored. The examples in the clearer wording resemble misses of the first sample, so that column
  flatters it. The cutoffs per kind rest on very few names.
- Better or more candidates was not tested. Gemini and DeepSeek speeds come from different runs.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-30-gemini-fresh-names.zip`: 31 files, SHA-256 starts `0f92b78ad6e9408f`.
Holds company text; kept out of this repository.
