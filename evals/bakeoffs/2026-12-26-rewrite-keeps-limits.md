---
summary: "Refusing a rewritten answer sentence that lost a condition, name, date or speaker: what it stops and what it costs."
kind: decision
status: current
read-when: changing how the brain rewrites or drops the sentences of an answer
---

# A rewrite must keep what narrows the sentence

"If the goods go to the POP warehouse, add 7 days" was rewritten to "Add 7 days", checked against a quote
that does not name the warehouse, and accepted with a source. The check cannot miss what only the sentence
said. A plain comparison of the two texts now refuses such a rewrite; no model is asked.

## What is compared

Conditions, exceptions, "only", "not", before, until and after, numbers and dates, names, and who said it.
A lost one counts only when the quote does not have it either: then nobody else can notice. A lost "proposed"
always counts, and so does a name that stands only in the source's title.

## Result

All 274 different accepted rewrites in the drafts of that night (94 sentences, no model call), all read:

| | Rewrites |
| --- | --- |
| Refused | 102, for 31 sentences |
| of these, wider than the sentence, or no longer clear | 67 |
| of these, still a right statement | 35 |
| Accepted | 172 |
| of these, lost a condition or exception | 0 |

- The cost: 35 right statements, about one in six of the right rewrites. Most had lost a side remark or a
  name that did not matter there.
- Some accepted ones lost something smaller: the word "estimate" in a lead-in, "a separate account says", and
  Ross as the one who asks, where the old check was not shown the title that names it.
- Only English condition words are compared. In a Chinese sentence only numbers and Latin names are.
- One reader, who also built it and adjusted it on these same rewrites, so new drafts may do worse.
- To do once it is live: count the refusals again on the first 20 new answers. The log line `rewrites:` gives
  the rewrites made and how many lost something, per answer and without text.

## A stricter version, tried on the same rewrites

An automatic fix (#2932) also compared lead-ins ("Standard windows:") and every closing contrast ("not the
whole order at once"). It refused 135 of the 274, not 102; nearly all of the extra 33 were right statements,
and none that was refused before was accepted. Since #3050 a lead-in with a colon is left out again, unless it
limits the sentence itself ("Except for one customer:"), and a lost closing contrast counts only after "all",
"every", "any" or "each", or as "not those ...". That refuses 103: the same 102, and one right statement whose lead-in said "not yet
approved".

## Telling the rewriter to keep them did not help

Tried the same night: one more line in the rewriter's instruction, to keep each condition, name, date and
speaker. 66 sentences that had failed their first check, two passes for each instruction, 264 rewrites.

| | Today | With the line |
| --- | --- | --- |
| Accepted | 72 | 72 |
| Refused, lost something | 45 | 36 |
| Refused by the second check | 7 | 19 |
| Refused, spoke about the evidence | 8 | 5 |

What the rewriter keeps, the quote does not support, so the second check refuses it instead. The
instruction stays as it was. Do not try this line again.

## A right sentence rewritten only for its wording

A supported sentence is also rewritten when it copies a private source. There a refusal costs a right
sentence, and its quotes already hold all it says, so the second check can judge the rewrite. For these only
a lost "proposed" is refused. The drafts above hold 15 such rewrites, of 15 sentences; the full comparison
would have refused none of them, but it did refuse one in the tests.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-26-rewrite-keeps-limits.zip`: 4 files, SHA-256 starts `cecc20dac42a19e3`.
Holds company text; kept out of this repository.
The instruction test: `2026-12-26-rewrite-instruction.zip` in the same folder, 3 files, SHA-256 starts `ea2d3b999383087e`.
