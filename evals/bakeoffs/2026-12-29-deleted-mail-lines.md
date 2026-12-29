---
summary: "Which report lines rest only on a deleted message: the two questions, measured on made-up cases with Muse Ember 1.1."
kind: proof
status: current
read-when: changing removed_report.md, removed_elsewhere.md, the check of reports held for deleted mail, or its model
---

# Does a report line rest only on a deleted message? (#1921, 2026-12-29)

Question: when a message is found in Junk or Deleted Items, which lines of a report rest
on it and on nothing that remains? Asked by the release owner.

Model: the private-talk seat's `meta/muse-ember-1.1` through OpenRouter (live's backup
route), low effort, temperature 0, the code path of `brain/intake/private_reports.py`
(`_judged`) without a database. Prompts `removed_report.md` then `removed_elsewhere.md`.

Sample: 28 invented reports from 25 invented business facts; 4 of them long (21 lines).
Truth is by construction. Each report has lines that rest only on the deleted message,
lines the rebuilt conversation or another cited source also says, near misses (same
subject, another value or no answer), lines carrying one fact of each kind, and lines no
message told.

| Line | Right answer | Run 1 wrong | Run 2 wrong |
|---|---|---|---|
| Only in the deleted message | cut | 0 of 60 | 0 of 60 |
| Near miss remains | cut | 0 of 60 | 0 of 60 |
| One fact said elsewhere, one not | cut | 0 of 60 | 0 of 60 |
| Also said elsewhere | keep | 5 of 60 | 2 of 60 |
| Told by no message | keep | 0 of 224 | 0 of 224 |

No report blanked, no unreadable reply that blanked one. Cost $0.057 and $0.054
(268 calls each), about $0.002 a report; 70 s a run, six reports at a time.

Decision: ship both questions. The errors are on the safe side.

Limits: the facts are short and the retellings close to them. Real reports are longer and
their summaries were not tested: a summary that tells a deleted fact nothing else says
blanks the whole report. Judge the first real held check before trusting these numbers.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-29-deleted-mail-lines.zip`, 8 files, sha256 c448e153804fa642.
