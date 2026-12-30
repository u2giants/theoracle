---
summary: "Gemini Decision 2 on fresh names, and other ways to ask it. Clearer wording, duplicates added together and a 0.9 cutoff: 2 wrong joins on 293 proof names against 18 for DeepSeek."
kind: decision
status: current
read-when: changing the wording, context or cutoff of name matching
---

# Gemini Decision 2 on fresh names (2026-12-30)

Follows [the first test](2026-12-30-decision-models-matching.md). Albert asked whether the way we ask could reduce
Gemini's misses ([#3071](https://github.com/u2giants/theoracle/issues/3071)).

## Decision

- **Name matching asks Gemini with the clearer wording, adds the certainty of all listed things together and joins to
  the largest at 0.9** (the coordinating session, 2026-12-30, under Albert's Q215 rule that wrong joins matter more).
  It replaces 0.7, which was our reading of the first test and not Albert's number.
- DeepSeek 1214, then Ember, answer what Gemini refuses or fails.
- Two entries that share the certainty (0.2 or more each, 0.7 together) are noted as a possible double and not joined.
  In the first two samples 4 of 8 such pairs were judged the same thing.
- Not now: DeepSeek as a second opinion between 0.8 and 0.9. Unsure names keep Gemini's best guess, so it can be tried.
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
No call failed in the 2,700 calls of the five ways of asking. Total cost, with the proof, about $0.90.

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

## Proof of the chosen way

300 other live names, frozen after the rule was fixed and answered through the code that ships. One example in the
wording changed before this run. Two blind AI judges read 134 of them and disagreed on 7, so 293 count. Of 30 names that nobody joined, none had
a match.

| Setup | Wrong joins | Misses | Cost per 1,000 | Median / p95 seconds |
| --- | --- | --- | --- | --- |
| Gemini, the chosen way | 2 | 11 | $0.149 | 0.7 / 1.0 |
| DeepSeek 1214 | 18 | 4 | $0.342 | 1.8 / 4.8 |

Neither failed a call. Of the 7 disputed names Gemini joined 3 and DeepSeek 6. These times include a new connection for each
call.

## A second decision model for the unsure names

Albert's idea: send what Gemini is less than 90% sure of to a model with another view. Wrong joins / misses, on the two
fresh samples together (591 names):

| Rule | Wrong / missed |
| --- | --- |
| Gemini with the first wording, 0.7 | 18 / 29 |
| First wording; under 0.9 Gemini and Snap 1.3 agree | 20 / 21 |
| First wording; under 0.9 Gemini and Drex Max v2.5 agree | 15 / 25 |
| **The chosen way** | 4 / 27 |
| The chosen way, unsure guesses join when Snap agrees | 22 / 13 |
| The chosen way, unsure guesses join when Drex agrees | 15 / 16 |
| The same, when Drex agrees and is itself 0.9 sure | 5 / 25 |

It helps the first way of asking and hurts the chosen one, so it is not built. Two joins here were not judged and count
as wrong; Drex left 2 names unanswered.

## Limits

- The counts are small; 2 against 3 wrong joins is no difference.
- Many combinations were scored. The examples in the clearer wording resemble misses of the first sample, so that column
  flatters it. The cutoffs per kind rest on very few names.
- Better or more candidates was not tested. Gemini and DeepSeek speeds come from different runs.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-30-gemini-fresh-names.zip`: 52 files, SHA-256 starts `bea44e6f46cbdccc`.
Holds company text; kept out of this repository.
