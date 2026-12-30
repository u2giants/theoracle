---
summary: "A question for short removed sentences a report repeats word for word: true lines cut, wrong cuts left."
kind: proof
status: current
read-when: changing confirm_repeat.md, the word-for-word rule of held reports, or its model
---

# Should a short word-for-word repeat be confirmed before it is cut? (#1921, 2026-12-29)

A live check cut 7 report lines, all wrongly: each repeated a one- or two-word piece of an
email signature or quoted history that the rebuild had dropped. The release owner asked for
a repeat of fewer than three words to name the line only, and go to a confirming question.
A repeat of three words or more but under 12 characters does the same (added in review,
same prompt, no new model run).
It ships only if no true case is lost.

Model: the private-talk seat's Muse Ember 1.1, low effort, through OpenRouter, two runs of
each set, the whole `_judged` path. All made-up cases were written by the implementing
session (Claude Sonnet 5.6).

| Set | Cases |
| --- | --- |
| Frozen before the first run | 44 true (16 under 12 characters, 14 written by someone other than the person concerned), 10 false |
| Real wrong lines of that check | 7 |
| Held out, frozen before the second wording ran | 24 true, 16 false |

## Results (both runs the same)

| Design | True lines lost, first set | True lost, held out | False cut | Real wrong lines cut |
| --- | ---: | ---: | ---: | ---: |
| Old rule: a repeat of 12 characters is cut (losses by code: the short ones the first question misses) | 5 of 44 | 6 of 24 | every 12+ character one | 7 of 7 |
| `confirm_line.md`, repeats from 12 characters | 15 of 44 | not run | 0 of 10 | 1 of 7 |
| `confirm_repeat.md`, repeats from 12 characters | 5 of 44 | 6 of 24 | 1 of 26 (both sets) | 1 of 7 |
| `confirm_repeat.md`, repeats from 4 characters (shipped) | 0 of 44 | 0 of 24 | 1 of 26 (both sets) | 1 of 7 |

- `confirm_line.md` asks whether the line tells the fact about the same person as the
  removed sentence. A fragment such as a warning or a salary figure is often written by
  someone else, so it answered no.
- The second wording was written after seeing those losses, so only the held-out set is
  independent of it.
- The losses left at 12 characters were repeats under 12 characters, which no rule matched
  and the first question missed; they are lost the same way without this change.
- The two cuts left: a three-word person's name, which the rule still cuts outright, and one
  made-up two-word name the question could not tell from a fact.

Questions added on the live check that prompted this: 23 for 138 held reports (about one
hundredth of a cent each, cached).

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-29-confirm-a-short-repeat.zip` (cases, harnesses,
results; 13 files, SHA-256 starts `06b392bc575a8fec`; holds the 7 real lines, so it is not in
the repo).
