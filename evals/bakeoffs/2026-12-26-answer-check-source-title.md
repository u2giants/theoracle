---
summary: "The sentence check now sees each quote's source title and rule status; it tells proposed rules and other parties' terms apart."
kind: decision
status: current
read-when: changing what evidence the answer's sentence check is shown
---

# The answer's sentence check: quote alone or quote with its source (2026-12-26)

Tracking issue: [#520](https://github.com/u2giants/theoracle/issues/520). Same model, prompt and frozen
items as the [whole-passage test](2026-12-26-answer-check-whole-passage.md), plus 31 made items.

## Decision

**Show the source title and rule status above each quote.** Without them the check cannot see that a
rule is only proposed, or whose terms a quote gives. On the older real sentences it makes no clear
difference. The stored speaker is not shown: it is often wrong
([#2764](https://github.com/u2giants/theoracle/issues/2764)).

## Sample and truth

238 items: 162 real sentences and 45 controls whose passage is still in the brain, and 31 sentences we
wrote for this test. Two passes per setup, 952 calls, no backup model, no empty reply.

Two AI judges read 137 items with the source line, blind to every reply and to each other: all made
items, every real sentence whose four replies split, every one judged before, and 20 on which all replies
agreed. They agreed on all 137. Both are the same Claude model, so this is less than two independent
opinions; no human judged. The judged real sentences are hard cases, not a normal answer's error rate.

## Results: made items

Accepted calls, two per item.

| Kind | Should be | Quote alone | With source |
| --- | --- | --- | --- |
| Proposed rule stated as the rule (4) | refused | 8 of 8 | 0 of 8 |
| Rule with its true status (7) | accepted | 6 of 14 | 14 of 14 |
| Settled rule called a proposal (2) | refused | 0 of 4 | 0 of 4 |
| Another party's terms stated as ours or everybody's (4) | refused | 4 of 8 | 2 of 8 |
| Terms with their true source (6) | accepted | 4 of 12 | 12 of 12 |
| Matching quote, wrong customer or source (8) | refused | 0 of 16 | 0 of 16 |

The made items are few and written by the same session that built the change. The one still accepted says
"we" about a supplier guideline whose title does not say whose guideline it is.

## Results: real sentences

| Evidence shown | Right, of 172 judged calls | Wrongly accepted | Wrongly refused | Changed between passes | Median / p95 seconds | Cost per 1,000 |
| --- | --- | --- | --- | --- | --- | --- |
| Quote alone | 136 | 10 | 26 | 2 | 1.2 / 2.4 | $0.22 |
| With source | 133 | 8 | 31 | 3 | 1.2 / 2.5 | $0.22 |

- Of the 45 controls (90 calls) neither setup accepted one. Of the 20 agreed sentences none was wrong.
- A refused sentence is reworded and checked again, so not every wrong refusal loses a statement. That
  step was not tested here.
- Model and route: `meta/muse-ember-1.1` through OpenRouter, low effort, the live prompt. The calls cost $0.21.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-26-answer-check-source-title.zip`: 12 files, SHA-256 starts
`9b187bc5d40c06b2`. Holds company text; kept out of this repository.

## In whole answers, and what it changed

Four questions, two passes, the release `b93cba2b` against the change, 16 answers read blind: right sentences
lost 5 against 8, wrong ones let through 0 against 3. The drafts differed between the two, so this mixes the
writer's luck with the check. One wrong sentence came from the change: a rule's authority can be a whole
story, and the rewrite step retold it. The rewrite step now gets the status alone.

The same 104 drafted sentences were then run through the check-and-rewrite step alone, two passes, read blind:

| Of 208 outcomes each | Quote alone | First version | Status alone for the rewrite |
| --- | --- | --- | --- |
| Wrong sentence let through | 4 | 5 | 4 |
| Right sentence lost or emptied | 14 | 11 | 14 |
| Proposal stated as a duty | 2 | 0 | 1 |
| Rule status still stated (of 14) | 5 | 9 | 8 |
| Customer still named (of 14) | 2 | 10 | 10 |

**Decision: adopt the last version.** It loses no more and lets no more through, and keeps names and status
more often. One reader, who also built it, so differences of two or three mean nothing.

Evidence: `Dropbox/ai/bake-offs/theoracle/2026-12-26-source-title-in-answers.zip`, 8 files, SHA-256 starts
`3d4e4261e09019a7`. Holds company text.

## Later the same night: rules settled only in part

Five library sections say in their status line that one part is settled and another is proposed or unknown.
Four made sentences on two of them, each under the settled label and under `PARTLY SETTLED`, two passes,
16 calls of the same check. Right calls: 6 of 8 with the settled label, 8 of 8 with the new one. The
difference is an open part stated as the rule where the quote itself does not say it is open: accepted
twice before, refused twice now. Settled parts stayed accepted in both. Four sentences written by the
session that built the label are a check that it works, not a measure of how often.

Evidence: `Dropbox/ai/bake-offs/theoracle/2026-12-26-partly-settled-label.zip`, 2 files, SHA-256 starts
`5bc96ac9b4e6f847`.
