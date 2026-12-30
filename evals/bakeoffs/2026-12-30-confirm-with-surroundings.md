---
summary: "Confirming questions saw one line alone: a second look at a short line with its heading and neighbours, only after a clear no."
kind: proof
status: current
read-when: changing confirm_place.md, confirm_line.md, confirm_repeat.md, PLACE_WORDS, or the check of held reports
---

# Does a confirming question need the lines around it? (#1921, 2026-12-30)

Question, from the review findings #2961 and #2971: a confirming question sees one report
line. A bare name under a heading about firing, or a fact two lines tell only together,
gets a clear no. Show it the heading and the neighbouring lines.

Model: the private-talk seat's Muse Ember 1.1, low effort, temperature 0, through
OpenRouter, two runs of each set.

## Shipped

The two existing questions are unchanged. When one answers a clear no about a line of 30
words or fewer, `confirm_place.md` is asked with the heading and the line on each side.
Its answer can only add a cut, so context cannot lose what was caught before. In live
reports 3.9% of lines are that short; most are long relation lines that carry their own
subject and sources.

| Set | Before, run 1 / 2 | After, run 1 / 2 |
| --- | ---: | ---: |
| 125 several-line cases: lost | 0 / 1 | 0 / 0 |
| 125 look-alike business lines: cut | 1 / 0 | 0 / 0 |
| 68 short-repeat true lines: lost | 0 / 0 | 0 / 0 |
| Short-repeat false and real wrong lines: cut (of 33) | 2 / 1 | 2 / 2 |
| New, 12 true cases (6 a name under a heading, 6 a split fact): lost | 6 / 7 | 2 / 2 |
| New, 23 lines in harmless lists of names: cut | 0 / 0 | 0 / 0 |
| Unseen after the wording was fixed, 6 true cases: lost | 3 / 3 | 0 / 0 |
| Unseen, 8 harmless lines: cut | 0 / 0 | 0 / 0 |

The new cases were written by the implementing session and frozen before any wording
(`new.json`, sha256 83c3a09d32349e9c). The second question's wording was then tuned on the
125 business lines and these cases, so the unseen set (`holdout.json`, sha256
85326ee9baa94040, frozen after) is the check on that. The two still lost are name lists
under a heading where the removed sentence names two people: the first question names no
line, so no confirming question is reached. That is unchanged by this work.

## Rejected

- Context inside the two existing questions: they said no more often. Asked 20 times, one
  true case was cleared 11 times with context and 0 times without.
- The second question's first wording: cut 15 and 10 of the 125 business lines.
- Adding "when in doubt answer true": cut 8 and 7 of the 33 short-repeat false and real
  lines.
- The best wording asked about every line: cut 3 and 6 of the 33, all long relation lines.

A report also stays blank now when the month's money runs out at a confirming question;
before, the line was cut and the report came back.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-30-confirm-with-surroundings.zip`, 22 files, sha256
4c3917a6c27d9d6a. The two older sets are in the 2026-12-29 confirm archives.
