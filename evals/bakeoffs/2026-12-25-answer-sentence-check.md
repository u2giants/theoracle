---
summary: "The answer's sentence check: Muse Ember through OpenRouter judges far better than GLM-5.3 Flash; GLM at low effort accepts the most unsupported sentences."
kind: decision
status: superseded
read-when: changing the model or effort of the answer's sentence check or rewrite
---

# The answer's sentence check (2026-12-25)

Superseded by the [eleven-model test](2026-12-25-answer-sentence-check-wide.md) of the same day.

Tracking issue: [#1920](https://github.com/u2giants/theoracle/issues/1920). The release coordinator chose the three setups.

## Recommendation

Keep the checks on Muse Ember. Do not set GLM-5.3 Flash to low effort (PR #2526): it
accepted 28 sentences that go beyond their passage where Ember accepted 2.

Ember's misses are mostly true sentences refused (14 of 78 against 2 wrong accepts).

Left as it is: GLM-5.3 Flash at default effort still takes the checks when both Meta and
OpenRouter fail for Ember, and there it wrongly accepted 11 of 51.

## Sample and truth

200 sentences from stored answers and 60 controls (the same sentences with another
answer's passage), fixed by seed, two passes. Every setup must refuse the controls.
The 39 real sentences on which any two replies disagreed were judged by the AI session
that ran the test, blind to which setup said what (one judge, not a human), strictly: a name or an effect the
passage does not state is not supported. The other real sentences were not judged.

## Setups

Ember: `meta/muse-ember-1.1` on OpenRouter as the app sends it (low effort, 16,000
tokens, host Google). GLM: `z-ai/glm-5.3-flash` on OpenRouter, 800 tokens, default
effort (as today) and `effort: low`. All temperature 0, JSON reply, no-retention hosts.
The GLM replies are from a run about 75 minutes earlier on the same items.

## Results (520 calls each)

| | Ember | GLM default | GLM low |
| --- | --- | --- | --- |
| empty replies | 0 | 105 | 10 |
| median / p95 seconds | 1.4 / 2.7 | 2.2 / 5.6 | 0.7 / 1.5 |
| controls accepted | 0 of 120 | 0 of 114 | 0 of 118 |
| disputed, judged right | 62 of 78 | 30 of 51 | 34 of 75 |
| disputed, wrongly accepted | 2 | 11 | 28 |
| disputed, wrongly refused | 14 | 10 | 13 |
| cost per 1,000 checks | $0.22 | $0.19 | $0.05 |

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-25-answer-sentence-check.zip`: 19 files,
SHA-256 starts `7c9ca78bd51b5b7d`. Holds company text; kept out of this repository.
