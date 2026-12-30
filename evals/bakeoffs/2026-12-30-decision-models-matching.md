---
summary: "Drex Max v2.5, Gemini Decision 2, D1.3 Ultra and SubQ Snap 1.3 on name matching and the answer check, against Ember and DeepSeek 1214. Gemini makes far fewer wrong joins than DeepSeek."
kind: decision
status: current
read-when: choosing a model for name matching or the answer's sentence check, or considering a decision model as a filter
---

# Decision models on name matching and the answer check (2026-12-30)

Albert asked for this test and named the four models. It reuses the frozen items of
[Ember against DeepSeek 1214](2026-12-30-ember-deepseek-1214.md).

## Decision

- **Name matching runs on DeepSeek 1214, fp8 hosts, with Ember as backup** (Albert, 2026-12-30, Q208 A). He chose
  before these results existed.
- **Later that day Albert chose Gemini Decision 2 for matching (Q215).** How it is asked and its cutoff:
  [fresh names](2026-12-30-gemini-fresh-names.md). The next line is the state before that.
- **Gemini Decision 2 is the better matcher here:** as often right as DeepSeek, 4 wrong joins against 23 at a 0.7
  cutoff, 17% cheaper. It misses more (24 against 3). Not adopted: Albert picks models.
- **No decision model as a filter in front of DeepSeek.** The best safe one (Snap) saves about $1.40 a day.
- **Answer check: keep Ember.** Drex comes close at a twentieth of the price, but its cutoff was chosen on the same items.
- **Google may use and read our text** (Albert, 2026-12-30: "i don't mind if Google uses and reads our text. lets set
  up the first 10,000 to go through the free channel"). Not built yet; it covers Gemini Decision 2 for name matching.
- **Drex is not for company text yet.** The account shows standard data retention, not zero retention.

## Earlier tests

December 1 and 8 tested D1.3 Ultra; December 8 added Snap 1.3 and Gemini Decision **1**. December 22 tested Gemini
Decision 2 on document connections only. Drex was never tested, and none of the four on this matching set.

## Sample and truth

- **Matching:** the same 240 live names, two passes, with candidates given as choices. Two AI judges read, blind, the 22
  names where a decision model left the answer Ember and DeepSeek shared, plus 14 others. They agreed on 35 of 36,
  changed 3 shared answers and none of the 14. 238 names count, 126 calls of 476 have a true match.
- **Answer check:** 122 judged calls of the frozen 260 items, the same as in the earlier record.

No human judged. The question wording for decision models is new and was not tuned. Cutoffs were read off this sample.

## Models and routes

Drex `drex-max-v2.5` (Nace), `gemini-decision-2` (Google direct), `liquid/d1.3-ultra` (OpenRouter), `subq-snap-1.3` (SubQ).

## Results

Matching, 476 calls. Every model gave the same answer in both passes, apart from DeepSeek and Ember.

| Setup | Right | Wrongly joined | Missed | Median / p95 seconds | Cost per 1,000 |
| --- | --- | --- | --- | --- | --- |
| Ember | 437 | 31 | 8 | 1.2 / 2.9 | $0.283 |
| DeepSeek 1214, fp8 | 450 | 23 | 3 | 2.7 / 9.5 | $0.173 |
| Gemini Decision 2 | 452 | 14 | 10 | 0.1 / 0.2 | $0.144 |
| Gemini Decision 2, 0.7 cutoff | 448 | 4 | 24 | | |
| Snap 1.3 | 448 | 22 | 6 | 0.2 / 0.3 | $0.058 |
| Snap 1.3, 0.7 cutoff | 436 | 6 | 34 | | |
| Drex Max v2.5 | 436 | 8 | 30 | 0.3 / 0.5 | $0.051 |
| D1.3 Ultra, 0.7 cutoff | 442 | 6 | 28 | 0.2 / 0.3 | $0.055 |

As a filter: a sure "none of these" ends the call, the rest goes to DeepSeek ($0.173 alone).

| Filter | Calls skipped | True matches lost, of 126 | Total cost per 1,000 |
| --- | --- | --- | --- |
| Snap, 0.8 | 54% | 0 | $0.138 |
| D1.3 Ultra, 0.8 | 36% | 0 | $0.166 |
| Drex, 0.8 | 66% | 10 | $0.110 |
| Gemini, 0.8 | 63% | 0 | $0.207 |

Answer check, 122 calls. Each decision model is shown at its best cutoff.

| Setup | Right | Wrongly accepted | Wrongly refused | Cost per 1,000 |
| --- | --- | --- | --- | --- |
| Ember | 104 | 6 | 12 | $0.207 |
| Drex Max v2.5, 0.7 | 102 | 8 | 12 | $0.010 |
| D1.3 Ultra | 94 | 14 | 14 | $0.010 |
| Snap 1.3 | 94 | 26 | 2 | $0.012 |
| Gemini Decision 2 | 84 | 20 | 18 | $0.029 |

Drex refused 2 of 1,000 calls over its free limit of 120 a minute. The whole run cost $0.18.

## Cheaper filters, agreed with Codex Astra and Gemini Neon High

Not built. In order:

1. Keep decimals, currency signs and separators when names are compared. Today `16` and `1.6`, or `360` and `$3.60`, become
   one entity, before any model is asked.
2. Do not ask a model about names without letters. Of 38 here, one had a true match, and its text was identical.
3. Write a first description only when two separate sources mention the name.
4. Skip descriptions for names without letters and for file names, after replaying real questions.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-30-decision-models-matching.zip`: 23 files, SHA-256 starts `70e00e4f8af574eb`.
Holds company text; kept out of this repository.
