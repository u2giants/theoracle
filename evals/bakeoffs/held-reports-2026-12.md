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
