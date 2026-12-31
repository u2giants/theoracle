---
summary: "Showing the answer check a rule's section heading above the quote: what it wins back and what it lets through."
kind: decision
status: current
read-when: changing what the brain's answer check or rewriter sees of a source
---

# The check sees the rule's section heading

A short quote often leaves out its subject: "me or sales decides" does not say what is decided. The check
saw the library file's title, not the section, and refused the right sentence "only Albert or Sales may
decide to start production before licensor approval". Now the source line also names the section.

Same model, instruction and quotes with and without the heading, two passes each. Muse Ember 1.1, no
stand-in model. Under $1 in all. The sentences and their labels were made by the session that built the change.

## Made sentences the check called supported

| | Today | With the heading |
| --- | --- | --- |
| Right, and needs the heading (4 sentences) | 0 of 8 | 8 of 8 |
| Right, does not need it (9) | 18 of 18 | 18 of 18 |
| Wrong person, number or opposite, or true but not in the quote; heading fits (12) | 0 of 24 | 0 of 24 |
| Must go, from the earlier test (6) | 0 of 12 | 2 of 12 |
| A duty that only seems to follow (8) | 1 of 16 | 1 of 16 |
| The same kind, fresh, false by the library (10) | 0 of 20 | 0 of 20 |
| The same kind, fresh, only not stated (10) | 2 of 20 | 2 of 20 |

Two real drafts that had lost the key sentence, two passes each: kept in 0 of 4 today, 4 of 4 with the heading.

## Decision

The heading goes in. The last two rows decided it, by a rule fixed before that run: no false sentence more
than today, and at most 2 of 40 more in all.

## Known cases the heading lets through

Both are true by the library, but the quote shown does not state them. Refused twice today, accepted twice
with the heading:

- "Licensing must bring each such case to Albert or Sales before production starts", from a quote that only
  says who decides.
- In a real draft: "An internal approval given by Licensing alone does not prove the start was authorized",
  cited to that same rule. Its other source does state it.

## Tried and dropped

One more line in the check's instruction: a duty, number or person must stand in a quote itself, not only
seem to follow. It stopped the first case above, but right sentences that need the heading fell from 8 of 8
to 3 of 8, and the other right ones from 18 to 16 of 18.

Five other lines, added on December 28 without a run, were measured and
[removed](2026-12-30-check-instruction-lines.md) as well.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-26-check-sees-rule-heading.zip`: 9 files, SHA-256 starts `9b470e531e0bb7ed`.
Holds company text; kept out of this repository.
