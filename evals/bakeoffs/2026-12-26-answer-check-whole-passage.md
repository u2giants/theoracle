---
summary: "Showing the answer's sentence checker the whole cited passage instead of the cited quote made it worse: 22 unsupported sentences accepted against 9, and no fewer true ones refused. Keep the quote."
kind: decision
status: current
read-when: changing what evidence the answer's sentence check is shown
---

# The answer's sentence check: cited quote or whole passage (2026-12-26)

Tracking issue: [#520](https://github.com/u2giants/theoracle/issues/520). Same model, prompt and frozen
items as the [eleven-model test](2026-12-25-answer-sentence-check-wide.md); only the evidence differs.

## Decision

**Keep the cited quote.** The whole passage lets more than twice as many unsupported sentences through
and does not save true ones. It also refuses sentences that the passage states almost word for word,
apparently because the rest of a long passage distracts the check. No model change was tested.

## Sample and truth

Of the 260 frozen items, 207 still have their full cited passage in the brain: 162 real sentences and 45
controls (a sentence with another answer's passage). Two passes per setup, 828 calls, no backup model.

Two AI judges read 89 sentences against the whole passage, blind to every reply and to each other,
strictly: a name, cause or qualifier the passage does not state is not supported. The 89 are every real
sentence on which the four replies split, every one judged in the earlier test, and 20 on which all four
agreed. The judges disagreed on 6, which are left out. No human judged. The scored set is therefore made
of hard cases; its shares are not the error rate of a normal answer.

## Results

Out of 128 judged calls (64 sentences, two passes). Changed = items of 207 with a different accept or
refuse in the second pass.

| Evidence shown | Right | Wrongly accepted | Wrongly refused | Empty | Changed | Median / p95 seconds | Cost per 1,000 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Cited quote (live) | 94 | 9 | 25 | 0 | 4 | 1.2 / 2.4 | $0.21 |
| Whole passage | 78 | 22 | 28 | 0 | 0 | 1.3 / 2.8 | $0.24 |

- With either judge alone the order is the same: 11 against 24, and 15 against 30, wrongly accepted.
- Controls accepted: none of 90 in either setup.
- Shared errors: of 19 agreed sentences with a joint verdict (9 accepted, 10 refused) none was wrong.
- Model and route: `meta/muse-ember-1.1` through OpenRouter, low effort, the live prompt. The test cost
  $0.19 on the key; the judges ran as Claude helpers.

These figures cannot be compared one to one with the earlier test, which judged against the quote.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-26-answer-check-whole-passage.zip`: 12 files, SHA-256 starts
`6811f7a899ec87fa`. Holds company text; kept out of this repository.
