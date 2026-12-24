---
summary: "The shipped two-model version finds 69% of document connections at 78% precision, against 23% and 76% for one prompt."
kind: decision
status: current
read-when: changing extract/pair_relations.py, its prompts, or the relations and relations_second seats
---

# Document connections: the version built into Oracle (2026-12-23)

**Result: the shipped code finds 69% of the known connections at 78% precision.** One prompt finds 23% at 76%.

## Question

The [pipeline test](2026-12-22-document-relations-pipeline.md) used Gemini Decision 2 to choose pairs. Oracle has no approved route to that model. This record tests a version without it, first in the trial harness and then as the code in `apps/brain/brain/extract/pair_relations.py`.

## What was built

1. DeepSeek V4.1 Flash 1214 and Mistral 5 Flash each reread the passage sentence by sentence and may add names found verbatim in it.
2. Each model labels every pair of known names, plus the pairs the rereads linked. Neither sees the other's answer.
3. A pair is kept if either model finds a relation with a verbatim quote. The `relations` seat wins when they differ.

Pairs that sit wholly in the previous passage are left to that passage. At most 900 pairs per passage are labeled, nearest names first.

## Sample and grading

The same 40 frozen passages as the pipeline test: 19 for choosing settings, 21 held out. Claude Opus 5.6 and Gemini 4 Neon judged blind and both had to approve. Claims first found by the shipped code were graded the next morning, not in the single sitting used for the rest, so judge drift could move its score slightly.

## Results

These scores count only connections with at least one name in the passage itself, because that is what the code labels. They are not comparable with the earlier record's table. Recall is the share of 1,048 approved held-out pairs.

| Method | Settings P / R / F1 | Held-out P / R / F1 | Kept per passage |
| --- | --- | --- | ---: |
| Mistral, one prompt | 0.68 / 0.20 / 0.31 | 0.76 / 0.23 / 0.36 | 15.1 |
| Trial harness, same method | 0.77 / 0.76 / 0.77 | 0.82 / 0.70 / 0.76 | 45.4 |
| **Shipped code** | 0.73 / 0.68 / 0.71 | **0.78 / 0.69 / 0.73** | 44.9 |

- Held-out 95% intervals for the shipped code: precision 0.73 to 0.81, recall 0.64 to 0.74.
- The shipped code scores a little below the trial. It also asks for a description, a stance and the type of each new name, and it does not pin the hosting provider. Which of these causes the gap was not tested.
- Both judges called 3.6% of the kept held-out connections unsupported.
- Accuracy by agreement, all 40 passages: both models give the same answer 0.88 (972), the first seat decides 0.64 (364), only the second seat sees it 0.58 (459). The code stores 0.9, 0.7 and 0.6 as confidence.
- Of 4,781 pairs that Decision 2 had rejected, the two models labeled 179 as relations. Dropping Decision 2 costs little.
- 40 passages took 1,063 calls for 6,881 pairs. The median passage took about 2 minutes and the slowest 9, with many running at once.

## Decision

- Uploaded documents use this method when both the `relations` and `relations_second` seats are filled. With the second seat empty, the one-prompt method runs as before.
- Seats: `relations` on DeepSeek V4.1 Flash 1214, `relations_second` on Mistral 5 Flash, both through OpenRouter. The seat value needs the `openrouter/` prefix; without it Oracle sends these models to Straitly, which was not tested.
- Not tested on email, Teams or ClickUp, which keep their own method.

## After review fixes

The table was measured before three review fixes: same-named things of different types stay apart, a timeout in one model no longer loses the passage, and an incomplete answer is asked again. Eight passages rerun after them gave 284 connections against 307, with 80% of the 262 already graded ones approved, against 79% before. Later changes fenced the source text in the prompts and limited calls to hosts that do not keep the text. Those two were not graded.

## Limits

- Twenty-one held-out passages is a small sample, and several variants were compared on it.
- Recall counts only facts that some tested method found.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-23-document-relations-production.zip` holds the harness, frozen sample, raw labels and all grades: 52 files, SHA-256 prefix `6a6692782763ecad`. It contains company text, so it stays out of this repository.
