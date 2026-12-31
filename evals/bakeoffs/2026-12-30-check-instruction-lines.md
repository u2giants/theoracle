---
summary: "The answer check with and without the five instruction lines on section headings: they refuse more right sentences than they stop wrong ones, so they are removed."
kind: decision
status: current
read-when: changing the instruction of the brain's answer check (support_check.md)
---

# Five lines on section headings in the answer check (2026-12-30)

An automatic fix (#2937) added five lines with an example to `support_check.md`: a heading can give the
subject of a quote, but who decides does not say who must notify them. They went live without a run.
Tracking: [#3050](https://github.com/u2giants/theoracle/issues/3050). The session chose the comparison; there is one model.

## Decision

**The five lines are removed.** The rule was fixed before the run: they stay only if with them fewer unsupported
sentences are accepted and more calls in all are right. The first held, the second did not.

## Sample and truth

- 83 sentences from the [test of the same day](2026-12-30-answer-check-drex-savant.md) on which both blind AI
  judges agree: 42 supported, 41 not.
- 56 made sentences from the [heading test](2026-12-26-check-sees-rule-heading.md), shown with the heading: 12
  supported, 44 not, labelled by the session that made them.
- Three made sentences that the lines quote as their own example do not count.
- Two passes each way. The other 647 sentences of that day ran once without the lines, unlabelled.

Muse Ember 1.1 (`meta/muse-ember-1.1`) on OpenRouter, hosts without retention, low effort, temperature 0.

## Results

| | With the lines | Without |
| --- | --- | --- |
| Judged: right, of 166 | 129 | 137 |
| Judged: wrongly accepted | 13 | 14 |
| Judged: wrongly refused | 24 | 15 |
| Made: right, of 112 | 111 | 109 |
| Made: wrongly accepted | 1 | 3 |
| Made: wrongly refused | 0 | 0 |
| All: right, of 278 | 240 | 246 |
| All: wrongly accepted | 14 | 17 |
| The lines' own example, of 6 (not counted) | 6 | 6 |
| Changed between passes, of 142 | 8 | 8 |
| Cost per 1,000 | $0.28 | $0.26 |

Of the 647 others, 180 were accepted without the lines and 184 with them (that day's own run).

## Limits

- The gaps are small: 3 wrong sentences against 9 right ones. A new sample could move them.
- 59 of the judged sentences were chosen because the models, Ember with the lines among them, disagreed. That
  leans a little against the lines.
- The example the lines were written for was refused without them too, in both passes.
- No human judged. No call failed. Seconds were not recorded. Cost in all: $0.32, on the tests-only key.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-30-check-instruction-lines.zip`: 10 files, SHA-256 starts `ef7ce9664d47c586`.
Holds company text; kept out of this repository.
