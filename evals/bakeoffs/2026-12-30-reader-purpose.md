---
summary: "Telling the reader what Oracle is for removes 94% of the bare numbers that become things and loses no answer, but a quarter of the useful names go too. Not ready to build."
kind: proof
status: current
read-when: changing what the reader (flat) names, its prompt, or a rule that skips names without a fact (#3070)
---

# Does the reader name useless things because it does not know its job? (2026-12-30)

For issue #3070. One frozen sample, outside the live system, four ways:

- **A** today's reader instruction.
- **B** A, and a name without a fact is dropped (order and item numbers from table rows are kept).
- **C** the instruction says what Oracle is for and what staff ask, and to name only what a statement about
  the work is about. The rest of the statement stays in it. No rule or example about numbers.
- **D** C and B together.

## Result

**C goes to the cause; B does not.** Purpose alone took bare numbers from 194 to 11. The fact condition alone left 164.
C is not ready: beyond the run-to-run difference it loses about 15 in 100 useful names.

| 196 passages unless stated | A | B | C | D |
| --- | --- | --- | --- | --- |
| Names | 3,252 | 2,993 | 1,974 | 1,891 |
| Bare numbers as things (order, item and invoice numbers not counted) | 194 | 164 | 11 | 10 |
| The same on the 83 passages never used for the wording | 103 | 88 | 6 | 6 |
| List choices, code tables, headings (45 passages, blind) | 47 | 42 | 17 | 17 |
| Item numbers found | 178 of 186 | 174 | 157 | 153 |
| Order, invoice and purchase order numbers found | 88 of 98 | 86 | 78 | 78 |
| Facts | 2,609 | 2,609 | 1,785 | 1,785 |
| Useful names of A left out (446; a repeat of A leaves out 40) | 0 | 44 | 109 | 130 |
| Useful customers, factories, licensors, items, orders, people without a fact, left out (of 54) | 3 | 32 | 22 | 40 |
| Answer points, passages with names and facts (of 158) | 112 | 109 | 109 | 108 |
| Answers lost, of 52 questions | - | 0 | 0 | 0 |
| Answer points from names and facts alone (of 158) | 104 | not run | 93 | not run |

- In tables, plain code already reads key columns without a model. It finds 18 of the 23 item numbers C misses, and 2 of the 15 order numbers.
- Facts that matter (45 passages, blind): about 78 only in A, about 43 only in C. Many of the other lost facts restate a table cell.
- From names and facts alone C lost 3 or 4 answers of 52. A live answer also has the passages, and there none was lost.
- What C loses most: people in messages, customers and items in table rows, documents.
- The locked list of kinds did not pull the reader back: "Metric" fell from 362 names to 71 with the list unchanged. It was not revised.
- C also costs less: reading $1.24 against $1.59 per 1,000, facts $0.92 against $1.09.

## Method

- 254 passages were drawn by hash, 114 of them behind the questions, and 85 more were drawn after the last wording. 196 were scored: 113 behind questions, 83 new.
- 52 questions: 13 real staff questions and 39 approved test questions. Seven real ones had no saved answer; judges set their points from the passages.
- C is the second wording. The first lost too many order and item numbers, so one line now says to name an order, item, invoice,
  shipment or contract by its code. That was seen in totals that included the question passages, so the 83 new ones are the clean check.
- Reader and fact step: `meta/muse-ember-1.1`, OpenRouter, no-retention hosts, effort low, temperature 0. 15 of 1,594 calls gave no usable reply; most hit the length limit.
- Two blind judges for names and facts and two for answers, arms hidden and shuffled. They are the same model, so their
  agreement (724 of 748 names) is not independent proof.

## Limits

- "Has a fact" sees only this sample. The live system sees every passage, so B and D leave out less there than shown.
- Message facts had one pass; live has three and knows the people. Matching was not replayed.
- Only names have a run-to-run figure. A gap of 3 or 4 answer points may be chance.

## What must change to adopt it

A wording that keeps people, customers and items at today's level, on passages not used here, with bare numbers still near zero.

Spent: $1.72.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-30-reader-purpose.zip`: 36 files, SHA-256 starts `acb0449891515f18`.
Holds company text; kept out of this repository.
