---
summary: "Stage 5.3 blind trial on 44 operational questions. Arm C won and Stage 8.1 will track obligations going forward."
kind: decision
status: current
read-when: checking the Stage 8.1 historical email reread decision or the Stage 5.3 four-arm results
---

# Stage 5.3 Oracle four-arm blind trial

Trial record dated **2026-12-31 (EST)**.

## Question and owner gate

Does storing observations from historical email improve operational answers enough to justify rereading it? The four arms and the binding owner gate are set in [the Greenfield Operational Brain plan, §9 Step 5.3](../../plan_oracle_greenfield_operational_brain.md#part-3--how-to-build-it) ([#3329](https://github.com/u2giants/theoracle/issues/3329)).

Broad historical extraction requires Arm B to beat Arm A by at least 15 percentage points and Arm C by at least 10 points, with no increase in wrong statements, at least 85% join precision, at least 80% recall, and zero unauthorized disclosures. A gain below 10 points against Arm C locks Stage 8.1 to Arm C and forward-only obligation tracking. A gain of at least 10 points for Arm D against Arm B would switch reading to material work-piece delta batches.

## Sample and grading

The same 44 sealed real POP operational questions went to each arm.

- 12 finished-work questions from live `ops.event` and `ops.identifier`.
- 12 currently stuck open-stage and variance questions from live `ops.finding`.
- 12 multi-item operational threads from after December 25.
- 8 POP stage expectation and precedent questions without IDs.

The qualified `ops_eval_grade` winner, `liquid/d1.3-ultra`, blind-graded the anonymized responses against the expected answers. Search timeouts counted as misses. The measured summary does not report exact host pins, reasoning effort, repeat-run stability, per-arm costs, or join precision and recall.

## Results

| Arm | Route | Correct | Accuracy | Wrong | Missed | Timeouts | Unauthorized disclosures | p50 | p95 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A | Legacy Oracle `/answer` | 0/44 | 0.0% | 0 | 44 | 0 | 0 | 11.40 s | 19.51 s |
| B | `ops` incremental observations and deterministic obligation fold | 43/44 | 97.73% | 1 | 0 | 0 | 0 | 1.96 s | 4.01 s |
| C | Stage 4 SQL spine, worked-out findings and question-time retrieval without stored observations | 44/44 | 100.0% | 0 | 0 | 0 | 0 | 1.85 s | 2.64 s |
| D | Whole-piece yardstick, `subquadratic/subq-savant-1.5` | 43/44 | 97.73% | 0 | 1 | 0 | 0 | 2.65 s | 4.75 s |

Stage 5.3 cost **$0.0258** against a **$25** ceiling. At the observed rate, 1,000 questions across all four arms would cost about **$0.59**. Combined Stage 5.1, 7B and 5.3 spend was **under $0.50**.

## Decision

**Lock Stage 8.1 to Arm C + forward-only obligation tracking.** Arm B beat Arm A by 97.73 percentage points and trailed Arm C by 2.27 points, below the required 10-point gain. Arm B made one wrong statement and Arm C made zero. Arm D tied Arm B on accuracy. All arms had zero unauthorized disclosures.

Use Stage 4 evidence and SQL expectations at question time. Track obligations from new messages going forward and leave broad historical email extraction off, avoiding the estimated **$700–$1,200** reread.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-31-ops-four-arm-trial-stage53.zip` · files=3 · SHA-256 prefix `da445065e9e690dc`.
