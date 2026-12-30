---
summary: "Drex Max v2.5, Muse Ember 1.1 and SubQ Savant 1.5 on 700 fresh sentence checks: Drex is the better backup, Ember stays first."
kind: decision
status: current
read-when: changing the model or backup of the answer's sentence check, or adding a decision model to it
---

# The answer's sentence check on fresh items: Drex, Ember, Savant (2026-12-30)

Albert named the three models (Q168) and asked whether Drex becomes the backup and whether it should be first. In
the [first test](2026-12-30-decision-models-matching.md) Drex's 0.7 cutoff was chosen on the same items it was
scored on, so this test uses new items and keeps that cutoff.

## Decision

- **Backup: Drex**, in place of GLM-5.3 Flash. It is right more often than Savant (90 against 76 of 118), lets
  about as many unsupported sentences through (24 against 23), and gives the same answer every time.
- **First: keep Ember.** It lets the fewest through (16). Using Drex first would save about $0.23 per 1,000 checks.
- **Chosen by Albert** (Q168 A, 2026-12-30): Drex as backup, Ember first. Not live yet: the check cannot call a decision model today, so it needs a small code
  change. Drex's free plan allows 120 calls a minute: enough for a backup, tight for a first choice.

## Sample and truth

- 730 items from answers of December 26 to 30 to 11 different questions, none in the earlier sample: 470 sentences with
  the best matching passage of a cited source, 230 with the second best passage, and 30 controls with another answer's
  passage. Quotes carry the source line the live check shows. The passage is chosen by shared words, as before;
  it is not always the quote the live check saw.
- Two passes, 1,460 calls per model.
- The models, or Drex with and without its cutoff, split on 63 sentences. Two AI judges read those blind, plus 24 on
  which all agreed. They agreed on 83 of 87. 59 split sentences count (30 supported, 29 not). No human judged.
- All 24 agreed ones were judged as the models had said. No model accepted a control.

## Models and routes

Drex `drex-max-v2.5` (Nace; question `support`, accepted at 0.7 or more). Ember `meta/muse-ember-1.1` (OpenRouter, hosts
without retention, low effort). Savant `subq-savant-1.5` (SubQ direct, low effort). Ember and Savant got the live prompt.

## Results

Out of 118 judged calls on the split sentences.

| Model | Right | Wrongly accepted | Wrongly refused | Changed, of 730 | Median / p95 seconds | Cost per 1,000 |
| --- | --- | --- | --- | --- | --- | --- |
| Drex Max v2.5, 0.7 | 90 | 24 | 4 | 0 | 0.2 / 0.3 | $0.01 |
| SubQ Savant 1.5 | 76 | 23 | 19 | 22 | 2.3 / 6.7 | $0.08 |
| Muse Ember 1.1 | 73 | 16 | 29 | 16 | 1.5 / 3.4 | $0.24 |

- **The gaps are uncertain.** Resampled by answer, the 95% range for Drex minus Ember is 0 to 33 right and -3 to 21 wrongly
  accepted; for Drex minus Savant, -5 to 32 right and -18 to 19 wrongly accepted. Four of Drex's 12 wrongly accepted
  sentences make the same claim.
- **A stricter Drex may beat Ember.** At 0.9 it scores 98 right, 10 wrongly accepted and 10 wrongly refused here, and
  90, 2 and 30 on the first test's 122 calls (Ember: 104, 6 and 12). That cutoff was read off these results, so it needs
  a third sample before anyone relies on it.
- GLM, today's backup, was not run again. On December 25 it had 77 of 122 right and 18 wrongly accepted.
- Every call got an answer. 56 of Drex's 1,460 were first refused, mostly for its free limit, and passed on a retry.
  Seconds leave out the time spent waiting for a retry.
- The test cost $0.48.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-30-answer-check-drex-savant.zip`: 15 files, SHA-256 starts `72d7031cbc7ea44c`.
Holds company text; kept out of this repository.
