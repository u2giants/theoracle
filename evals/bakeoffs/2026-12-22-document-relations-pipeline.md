---
summary: "Find widely, then label each pair independently: 81% recall at 82% precision on uploaded documents, against 27% for one prompt."
kind: decision
status: current
read-when: building or changing how the relations stage finds connections, or considering a find-then-label pipeline for another extraction stage
---

# Find widely, then label independently (2026-12-22)

**Result: 82% precision and 81% recall on held-out passages.** The best single-prompt model scored 77% and 27% on the same scale. The gain came from changing the method. No single model came close.

## Question

Albert judged the [ten-model test](2026-12-22-document-relations.md) scores far too low and asked for a brainstorm with DeepSeek (V4.1 Flash) and Codex (GPT-6.3 Astra, low). This record tests the ideas that came out of it.

## Why the scores were low

- One call per passage stops early. Of 1,298 true pairs in the first test, 394 were found by none of the eight chat models. Most were plain facts such as who belongs to which team.
- Most wrong answers were real links with the wrong type or direction. The production prompt never defines the relation types. `APPLIES_TO`, the most used type, was right half the time.

## What the advisers changed

All three agreed on separating finding from checking. Both advisers rejected the first design, in which the checker would keep, correct or drop a proposed answer, because a checker shown an answer tends to approve it. The tested design hides every proposal. In the second round both said missed names mattered more than a tie-breaker, which led to the reread step.

## Pipeline tested

1. **Pairs.** Gemini Decision 2 scores every pair of known mentions. Pairs at 0.25 or higher are kept.
2. **Sweep.** Mistral 5 Flash, DeepSeek V4.1 Flash 1214 and Muse Ember 1.1 run the production prompt plus a table of type meanings and directions, and an instruction to work mention by mention.
3. **Reread.** Mistral and DeepSeek reread sentence by sentence and may add names that were missed. An added name must appear verbatim in the text.
4. **Label.** DeepSeek, Mistral, Ember and GPT-6 Luna each see every pair, shuffled in batches of 15, without any proposed answer. Each gives the type, direction and a verbatim quote, or says there is no relation.
5. **Keep** a pair if any labeler finds a relation. The most common label wins, with ties going to DeepSeek.

Models and routes match the ten-model test.

## Sample and grading

The same 40 frozen passages were split by source into 19 for choosing settings and 21 held out. The judges were Claude Opus 5.6 and Gemini 4 Neon, blind, and both had to approve.

Opus became more lenient during the evening: regrading 177 old claims raised its approvals from 66 to 78. So all 2,651 held-out claims, old and new, were shuffled together and regraded in one sitting. The table uses only that regrade. The judges agreed on 88% of claims.

## Results on held-out passages

Recall is the share of the 965 pairs approved from any method.

| Method | Precision (95% interval) | Recall (95% interval) | F1 |
| --- | --- | --- | ---: |
| Mistral, production prompt | 0.77 (0.70–0.83) | 0.27 (0.24–0.31) | 0.40 |
| DeepSeek, production prompt | 0.74 (0.68–0.79) | 0.24 (0.20–0.28) | 0.36 |
| Decision 2, pairwise adapter | 0.71 (0.67–0.74) | 0.49 (0.42–0.56) | 0.58 |
| Mistral, type table and sweep only | 0.83 (0.78–0.87) | 0.30 (0.23–0.36) | 0.44 |
| Pipeline, DeepSeek as the only labeler | 0.86 (0.83–0.89) | 0.67 (0.60–0.75) | 0.75 |
| Pipeline, two of four labelers must see it | 0.86 (0.81–0.90) | 0.71 (0.65–0.77) | 0.78 |
| Pipeline, DeepSeek, Mistral and Luna label | 0.82 (0.78–0.85) | 0.80 (0.74–0.85) | 0.81 |
| **Pipeline, any of four labelers** | **0.82 (0.77–0.85)** | **0.81 (0.75–0.85)** | **0.81** |

- Both judges called 1.9% of the kept connections unsupported.
- For 160 sampled correct connections, the stored quote alone showed the claim in 84%, against 82% for Mistral and 57% for Decision 2 in the first test.
- Cost is about 3 cents per passage at list prices. The 441 usable uploaded passages would cost about 13 US dollars.

## Decision

- Build this pipeline for uploaded documents in place of a single-model seat. Three labelers (DeepSeek, Mistral, Luna) give the same score as four with one fewer model.
- If Decision 2 has no approved route, steps 2 and 3 can supply pairs without it. That version was not scored.
- Not tested on email, Teams or ClickUp, where the volume is far larger. Test it there before extending it.

## Limits

- Twenty-one held-out passages is a small sample, and several variants were compared on it.
- Recall is relative to what these methods found. Facts that every method missed are not counted.
- The labelers and judges use similar type definitions, which may favor the pipeline over the production prompt.
- Half of the Opus grades in the regrade came without visible reasoning. That applied to old and new claims alike.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-22-document-relations-pipeline.zip` holds the harness, frozen sample, raw labels, all grades, and the brief and replies from both advisers: 25 files, SHA-256 prefix `98ea10a55e13eb79`. It contains company text, so it stays out of this repository.
