---
summary: "Confirming questions saw one line alone: a second look at a short line with its heading and neighbours, only after a clear no."
kind: proof
status: current
read-when: changing confirm_place.md, confirm_deleted_place.md, confirm_line.md, confirm_repeat.md, PLACE_WORDS, or the check of held reports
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

## The same look for deleted mail (#2986)

The second look at a line the deleted-mail question names also saw one line alone. A short
line it clears is now asked once more with its surroundings (`confirm_deleted_place.md`).
Compared with the automatic fixer's draft (#2991), which shows every grouped line to both
follow-up questions with target and context marks. `two.json` is new and was frozen before
any wording (sha256 5217a90078ca2bfd); the other sets are from the deleted-mail record.
Two runs each.

| Set | Before | Second question (shipped) | Fixer's draft |
| --- | ---: | ---: | ---: |
| New two-line or heading cases, only in deleted mail: stayed (of 20) | 5 / 6 | 4 / 4 | 4 / 4 |
| Same shapes, told by no message: cut (of 13) | 0 / 0 | 0 / 0 | 0 / 0 |
| Same shapes, also said elsewhere: cut (of 6) | 0 / 1 | 0 / 1 | 0 / 0 |
| Deleted-only lines of both earlier sets: stayed (of 48 and 180) | 0 / 0 | 0 / 0 | 0 / 0 |
| Real lines live had cut wrongly: cut (of 36) | 1 / 1 | 1 / 2 | 1 / 1 |
| Earlier set, also said elsewhere: cut (of 60) | 2 / 3 | 3 / 2 | 2 / 1 |
| Earlier sets, told by no message: cut (of 60 and 224) | 0 / 0 | 0 / 0 | 0 / 0 |

The long real lines are over 30 words and are never asked the second question, so their
one-line difference is run-to-run variation. The two approaches tie on what they catch.
The second question was kept because it can only add a cut and leaves the existing
questions as measured.

The four lines that stay are bare items under a section heading. The first question never
sees section headings, so it names nothing and no follow-up is asked (#2992).

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-30-confirm-with-surroundings.zip`, 41 files, sha256
74665ac714e2f76b. The older sets are in the 2026-12-29 confirm archives and the 2026-12-30
deleted-mail archive.
