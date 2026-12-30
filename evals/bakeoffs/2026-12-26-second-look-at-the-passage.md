---
summary: "A second look at the whole passage, only for a rewrite that lost a limit or a sentence its quote half supports: 167 of 196 dropped sentences come back, none of 14 wrong ones."
kind: decision
status: current
read-when: changing how the brain rewrites or drops the sentences of an answer
---

# A second look at the whole passage

Tracking issue: [#520](https://github.com/u2giants/theoracle/issues/520). Code: [pull request 2851](https://github.com/u2giants/theoracle/pull/2851). Asked for by the release chat after release 4fab5e7c.

[Refusing a rewrite that lost a limit](2026-12-26-rewrite-keeps-limits.md) cost too much on live answers: 14 rewrites refused in the
first seven answers, and no answer at all to "How many days are goods at sea from China to New Jersey?",
although the rule is settled and was found.

## Cause

The quote is often a fragment, such as one row of a table. A right sentence then looks unsupported, and a
rewrite from the same fragment must drop what the fragment lacks. Asking the rewriter again and naming the
lost words was not built: the fragment still would not support them, so the second check would refuse.

## Decision

The quote stays the evidence of the first check, because
[the whole passage alone let more unsupported sentences through](2026-12-26-answer-check-whole-passage.md) (22 of 128 calls against 9).
The passage is used only here:

1. A rewrite lost a limit: the original sentence is checked against the whole passage, and stays if supported.
   Else it is reworded once from the passage, under the same comparison and check. Else it is left out.
2. A sentence without a source number, half supported ("partly") by the quote beside it: checked once more
   against the whole passage, never reworded. "Not" gets no second look.

A sentence copied from a private message is never kept as written.

## Results

| Test | Result |
| --- | --- |
| 98 rewrites refused in earlier tests, two passes (196 looks) | 167 kept: 154 as written, 13 reworded. 29 left out |
| The 167, read by one reader against their passages | none clearly wrong, no limit lost, 4 borderline (one inference) |
| 14 sentences made wrong on purpose, two passes (28 looks) | none kept as written, 5 reworded and then right, 23 left out |
| Eight questions, one draft each, with and without the look, two passes | invoice answered 2 of 2 against 0 of 2; likeness, factory prices and customers one sentence more; early production and samples the same; licensor draft gave up |
| Sea-days, the same draft, before and after part 2 | "about 35 days" given in 0 of 4 and in 2 of 3 passes |
| Time added per answer | mostly 0 to 4 seconds, at most about 8 |

Cost: about $0.22.

## What this does not show

- The checker in these tests was partly the backup model, GLM-5.3 Flash, and in the last three passes and the
  14 wrong sentences only that one: test calls fall under the daily limit on Muse, a person's question does
  not. **Live answers are checked by Muse Ember 1.1, so live quality is still to be measured.**
- With the backup, invoice was answered in 0 of 3 passes, and 10 to 43 seconds per answer were seen.
- The first customers pass lost two sentences for reasons of the ordinary check: it varies between passes.
- The reader still sees only the short quote under a sentence that rests on the whole passage.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-26-second-look-at-the-passage.zip`: 12 files, SHA-256 starts
`2773b48ee8da092e`. Holds company text; kept out of this repository.
