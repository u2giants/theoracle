---
summary: "A confirming question for each report line the private-line question names: true cases kept, wrong cuts left, cost."
kind: proof
status: current
read-when: changing confirm_line.md, private_report.md, the check of held reports, or its model
---

# Does a second, single-line question remove the wrong cuts? (#1921, 2026-12-29)

A live check cut lines from 9 reports and none repeated a removed line. Question, from the
release owner: ask again about each named line, alone with the removed line it was named
with, and keep the line on a clear no. It ships only if no true case is lost.

Model: the private-talk seat's Muse Ember 1.1, low effort, through OpenRouter, two runs
of each set. Prompt `apps/brain/brain/prompts/confirm_line.md`.

## Frozen set, frozen wording

125 made-up cases written by another model (Codex, `gpt-6.2-sol`) from a plain brief that
does not hold the prompt, weighted to consequences, absences, paraphrases and facts that
several lines give away together (22). Prompt, cases and harness were fixed by checksum
before the first run. A case is lost when every one of its report lines is answered no.

| | Run 1 | Run 2 |
| --- | ---: | ---: |
| Cases lost | 0 of 125 | 0 of 125 |
| Several-line cases with a line kept | 5 | 8 |
| Lines telling only the business half, answered yes | 1 of 125 | 0 of 125 |

Every line kept in a several-line case names no person with the fact once the other line
is gone. Those cases lean on made-up reference codes, so they are easier to split than
report lines written in words.

## Wrong cuts, and the earlier made-up sets

The first wording lost 3 and 6 of 118 earlier cases and was rejected. The second, the one
shipped, was written after seeing those losses, so its result on the 118 is not
independent: 0 and 0 lost. Each wrong line was asked against every removed line of its
cut, which is stricter than live.

| Wrong lines still cut | Run 1 | Run 2 |
| --- | ---: | ---: |
| 2026-12-29 live check (5 distinct lines) | 4 | 2 |
| 2026-12-27 first live run (55) | 7 | 9 |
| 2026-12-27 one question (23) | 1 | 1 |

## Decision

Ship, for named lines only. A clear no keeps the line; a yes, an unreadable reply or a
failed call cuts it, as before. The deleted-mail question is not confirmed. About $0.0002
a named line. Not yet tried on a live check.

## Limits

Every set here holds sentences cut from conversations. Nothing was measured for a source
closed as private, such as a payroll or retirement paper left out whole (Q126), so a line
named with one of its lines is cut without the second question.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-29-confirm-a-named-line.zip` (21 files, SHA-256
`69c885bca149fa6f`). It holds report lines and removed lines from live, so it stays out of
the repository.
