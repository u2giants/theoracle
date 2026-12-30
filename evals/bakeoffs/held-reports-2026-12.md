# Does a report still say a removed private line? (#1921, 2026-12-25)

Model: the private-talk seat's Muse Ember (provider name `muse-ember`), low effort,
prompt `apps/brain/brain/prompts/private_report.md`. Real reports and real removed
lines from the live database, read only; only counts were kept.

Cases: 13 invented private lines, each repeated in a report, retold in it, or absent
from it; removed lines of 25 real conversations, the same three ways. A second model
call judged whether each real retelling still told something private.

| How the report was asked | Missed | False alarms |
|---|---|---|
| Whole report, invented repeated / retold | 6 of 13 / 0 of 13 | 0 of 13 |
| Whole report, real repeated / retold | 7 of 25 / 4 of 25 | 0 of 25 |
| Pieces of 2,500 characters, invented | 0 of 26 | 0 of 13 |
| Pieces, real repeated | 2 of 25 | 0 to 2 of 25 |
| Pieces, real retold, still private | 0 of 11 | |
| Pieces, real retold, nothing private left (answered no) | 3 of 14 | |

Adopted: pieces, the first prompt, and a plain word-for-word match before any call,
which covers the repeated misses. Also tried, with no gain worth their cost: a longer
prompt, pieces of 900 characters, five removed lines at a time.

Measure again on real reports before changing the prompt, the piece size, the seat
or its model.


## Line by line after a yes (2026-12-27, Muse Ember 1.1 through OpenRouter)

Five removed sentences from three task comments, against the 215 current reports that
read those tasks (one run; the map was still building).

| | Whole report | Line by line after a yes |
|---|---:|---:|
| Reports blank | 37 | 24 |
| Reports back with lines left out | 0 | 8 (16 lines) |

- None of the 15 distinct lines left out says any removed sentence.
- All the blanks come from a stretch answered yes while none of its lines is, asked
  alone. In 13 of the 18 such reports checked, no two neighbouring lines are either.
- 18 reports that a whole-report pass called clean were blanked or cut here: the answer
  moves with how the text is cut into pieces.

So the false yes belongs to the question (`private_report.md`: "If you are not sure,
answer true"), and line by line only narrows the loss.

## One question that names the lines (2026-12-27, same model and seat)

The report's lines and the removed sentences are numbered and asked together: which
report line says or implies which removed sentence. No second round.

Misses, two runs each, old question (pieces, yes or no) against the final wording:

| Made-up cases | Old missed | New missed |
|---|---:|---:|
| 64 (32 indirect), removed sentence alone | 0 | 0 |
| 64, removed sentence among 15 others | 1 | 0 |
| 30 written after the wording was fixed (22 indirect), alone and crowded | 0 | 0 |

In 15 of the 30 the removed sentence also carried ordinary business; a report line
telling only that business was never named.

False alarms on the live reports that read the three tasks (the map was still building,
so the set grew between runs):

| | Reports | Blank | Back with lines out |
|---|---:|---:|---:|
| Check on main | 259 | 42 | 0 |
| One question, first wording | 259 | 2 | 92 (169 lines) |
| One question, final wording | 325 | 0 | 28 (37 lines, 23 distinct) |

- No line named by either wording says any removed sentence.
- The first wording matched the ordinary business in a removed sentence; the final one
  says only the private part counts.
- 28 reports is still above the limit set for this change (about 10).

Cases, scripts and outputs: `Dropbox/ai/bake-offs/theoracle/2026-12-27-held-report-one-question.zip`.

## Two exact quotes with each named line (2026-12-27, same model)

The first live run of the one question (8:27 AM EST) cut 71 and blanked 6 of 350 reports
for three removed sentences: two absences, one of them beside ordinary business, and one
plain business question. A replay on the report text saved before it (245 of 357 reports,
a $1 cap) found no removed line or blanked report right: 55 of 56 distinct cut lines
wrong, 1 borderline.

Now each named line needs the private words copied from the removed sentence and the
words of the report line that repeat them; code keeps the line unless both are really
there. Same model as live (`muse-ember-1.1`, low effort), through OpenRouter, live's
backup route: the direct Meta key was not available offline. Test sets were frozen before
any wording was written.

Made-up cases (64, 30, and 24 new mixed sentences), each alone and among 15 others, two
runs per wording:

- Missed private lines: none in any run.
- Lines telling only the business half: none cut.
- One of two lines that only together tell it stayed once in three of the four runs.

All 357 saved reports, the three removed sentences asked of each (live asks a report only
about the cuts it rests on):

| | Cut lines, clearly wrong | Borderline lines | Blanked reports |
|---|---:|---:|---:|
| Before, replay of 245 reports | 55 distinct of 56 | 1 | 3 borderline, 1 wrong |
| Two quotes, first wording, run 1 | 2 | 1 | 1 borderline |
| Two quotes, first wording, run 2 | 6 | 1 | 2 borderline |
| Two quotes, final wording, run 1 | 4 | 1 | 1 borderline |
| Two quotes, final wording, run 2 | 3 | 1 | 1 borderline |

- The limit was 5 wrongly cut lines a run. Counted by every place a line stood, the first
  wording's second run broke it.
- In the lines still wrong, the private words quoted were right and the report words told
  nothing of them. The final wording says the report words must tell it on their own.
- No line any run removed from the real reports states a removed private fact.
- Spend $2.96 of a $4 limit. Titles were not saved, so none was asked.

Cases, scripts and outputs:
`Dropbox/ai/bake-offs/theoracle/2026-12-27-held-report-two-quotes.zip` (29 files,
SHA-256 `3c3e5a601d5e33e7`).
