---
summary: "The first question saw no section headings: a short line under one is now shown to it with the heading."
kind: proof
status: current
read-when: changing HEADED_WORDS, private_report.md, removed_report.md or the check of held reports
---

# Should the first question see headings? (#2992, 2026-12-30)

The first question of a held report's check sees lines without their section headings. Two
names in a list under a heading about firing, or a bare item under "cancelled", were never
named, so no later question looked at them.

Model: the private-talk seat's Muse Ember 1.1, low effort, temperature 0, through
OpenRouter, two runs of each set, the whole check run each time.

## Shipped

A report line of 8 words or fewer under a heading is shown to the first question as
"Heading: line", for private talk and for deleted mail. The prompts are unchanged, and the
confirming questions still get the line itself.

| Set | Before, run 1 / 2 | After, run 1 / 2 |
| --- | ---: | ---: |
| 125 several-line cases: lost | 0 / 0 | 0 / 0 |
| 125 look-alike business lines: cut | 1 / 0 | 0 / 1 |
| 101 short-repeat cases: true lines lost | 0 / 0 | 0 / 0 |
| 101 short-repeat cases: other lines wrongly cut | 2 / 2 | 2 / 2 |
| 12 name and split-fact cases: lost | 2 / 2 | 0 / 0 |
| 23 and 8 lines in harmless lists of names: cut | 0 / 0 | 0 / 0 |
| Deleted mail, earlier 180 deleted-only lines: stayed | 0 / 0 | 0 / 0 |
| Deleted mail, said elsewhere (of 60): cut | 3 / 4 | 2 / 4 |
| Deleted mail, 48 new deleted-only lines: stayed | 0 / 0 | 0 / 0 |
| Deleted mail, 60 noise lines: cut | 0 / 0 | 0 / 1 |
| Deleted mail, 36 real wrong cases: cut | 2 / 1 | 1 / 1 |
| Deleted mail, 20 two-line or headed lines: stayed | 4 / 4 | 0 / 0 |
| Unseen, private: 6 names under a heading, two to a sentence: stayed | 6 / 6 | 0 / 0 |
| Unseen, deleted mail: 3 bare items under a heading: stayed | 3 / 3 | 0 / 0 |
| Unseen: the same items under ordinary headings (9): cut | 0 / 0 | 0 / 0 |

The noise set has no headings, so its one cut is the model's own variation.

The unseen set was frozen before any run of it (`head-private.json` sha256 89a8280f352e887a,
`head-deleted.json` sha256 f1fafd8508377297).

## Also in the same change

Words that one line holds and that also run over two lines are now asked about for the
pair (the note from #2971). Covered by a test.

## Not changed

A line over 30 words is still not asked about a second time: asking every line cut more
look-alike lines (see [the surroundings record](2026-12-30-confirm-with-surroundings.md)).

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-30-first-question-headings.zip`, 61 files,
sha256 373f06209d3abc92.
