---
summary: "Gemini Decision 2 against DeepSeek 1214 on 313 live names of the first hours: on the 40 they decide differently, 0 wrong and 4 missed joins against 3 and 9. Keep Gemini."
kind: decision
status: current
read-when: judging the live quality of name matching, or thinking of going back to DeepSeek
---

# Gemini Decision 2 on its first live joins (2026-12-31)

Follows [the test on fresh names](2026-12-30-gemini-fresh-names.md). Reading the first live joins by hand left the
release owner unsure, so DeepSeek 1214, the backup, judged the same names
([#3071](https://github.com/u2giants/theoracle/issues/3071)).

## Decision

**Gemini stays the model that matches names.** DeepSeek makes more wrong joins and loses more right ones, and it repeats
the four wrong joins found by hand in the first reads.

## Sample and truth

- 163 live joins of December 31, 12:52 to about 1:31 AM EST, and 150 random names Gemini did not join by 2:00 AM
  EST. Same candidates as live; their descriptions are of the time of the test, so after the joins.
- Both models through the live code, one pass: Gemini joins at 0.9, DeepSeek at 0.7, as live. Gemini is scored on its
  live answers. Asked again it gave the same answer for 292 of 313.
- The models differ on 40 names. Two AI readers judged these and 20 controls blind. *Right* or *wrong*: both readers say
  so. *Doubtful*: all else, often two web channels of one shop. *Missed*: both readers name a right join that was not made.

## Result on the 40 names

| | Wrong | Doubtful | Missed |
| --- | --- | --- | --- |
| Gemini, 163 joins | 0 | 7 | 0 |
| DeepSeek, same names | 0 | 4 | 9 |
| Gemini, 150 not joined | 0 | 0 | 4 |
| DeepSeek, same names | 3 | 13 | 0 |

No errors on either side. 313 calls cost $0.05 with Gemini and $0.13 with DeepSeek (OpenRouter, tests-only key; DeepSeek
on 8-bit hosts that keep no text, low reasoning).

## Limits

- What both models get wrong alike was not judged here, apart from the controls. The four wrong joins found by hand are
  of that kind, and one of the 14 controls with a join was wrong for both. So this shows which model is better, not how
  many joins are wrong.
- The readers are AI models, not staff.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-31-gemini-live-joins.zip`: 10 files, SHA-256 starts `7276424a7e5098f9`.
Holds company text; kept out of this repository.
