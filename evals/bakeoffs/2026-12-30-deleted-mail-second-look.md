---
summary: "Deleted-mail check: a second look at each named line before the 'said elsewhere' question, after live cut 36 lines wrongly."
kind: proof
status: current
read-when: changing removed_report.md, confirm_deleted.md, removed_elsewhere.md, the check of reports held for deleted mail, or its model
---

# A second look at lines the deleted-mail question names (#1921, 2026-12-30)

Question: live's check of 3:53 PM EST 2026-12-29 cut 36 lines (34 distinct) in 14 reports,
and none said anything only the deleted mail said. Why, and what stops it? Asked by the
release owner.

Cause:

- The first question named lines for signature lines, the street address, pleasantries,
  an attachment tag and short asks, against its own instruction.
- The "said elsewhere" question presumes that naming was right and is asked about all the
  deleted sentences together. It answered no 108 of 126 times.
- 27 of the 36 were relation lines. No finding states them, so their own sources are
  never among the remaining lines.
- Support text was not cut off by length: it is asked in stretches.

Change: `confirm_deleted.md` asks about one report line against the deleted lines, "does it
tell any of this?", before the "said elsewhere" question. A sentence of three words and
twelve characters or more found word for word skips it.

Model: live's `meta/muse-ember-1.1` through OpenRouter (live's backup route), low effort,
temperature 0, `brain/intake/private_reports.py` without a database. Both sets were frozen
before the new wording was written. Real texts were rebuilt from stored chunks, not the
stored conversation files, so they differ slightly from what live asked.

| Line | Right answer | Before, run 1 / 2 | After, run 1 / 2 |
|---|---|---|---|
| Real lines live cut wrongly (36) | keep | 21 / 22 kept | 35 / 34 kept |
| Other lines of those reports cut here but not live | keep | 11 / 14 cut | 0 / 0 cut |
| New made-up: only in the deleted mail (48) | cut | 0 / 0 stayed | 0 / 0 stayed |
| New made-up: told by no message (60) | keep | 47 / 46 cut | 1 / 1 cut |
| Earlier set: only, near miss, one of two (180) | cut | 0 / 0 stayed | 0 / 0 stayed |
| Earlier set: also said elsewhere (60) | keep | 5 / 2 cut | 3 / 3 cut |
| Earlier set: told by no message (224) | keep | 0 / 0 cut | 0 / 0 cut |

Of the 34 distinct real lines it keeps 33 and 32. Spend $0.65 for all runs.

Decision: ship. No deleted-only line stayed.

Limits: the made-up facts are short. Relation lines still get no support text of their own,
so one that does tell a deleted fact is cut even when another of its sources says it.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-30-deleted-mail-second-look.zip`, 19 files, sha256 4fb61da85aeac655.
