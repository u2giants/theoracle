---
summary: "Step 4.2 precision gate for decision precedents in answers: single-function pilot, 50-record blind sample, >= 90% required before BRAIN_DECISIONS_IN_ANSWERS_ENABLED is turned on."
kind: proof
status: in-progress
read-when: deciding whether to turn on BRAIN_DECISIONS_IN_ANSWERS_ENABLED, or re-sampling decision extractor precision
---

# Decision precedents in answers — precision gate

Plan `plan_context_layer_and_messy_stream_brain.md` Step 4.2, issue #768. Counts only; no names or source text.

## Rule

`BRAIN_DECISIONS_IN_ANSWERS_ENABLED` stays `false` until one function's extracted records pass a blind review: a random sample of 50 records, each checked for (a) the quote is a real decision, approval, exception or override, (b) the decider is right (or rightly empty), (c) the subject is right. At least 45 of 50 (90%) must be fully correct. Below that, fix the extractor and re-sample; the bar is never lowered.

## Pilot

How to run: queue one worker job `decisions` with payload `{"function_id": "<id>", "limit": 200}`; then draw 50 records at random with `ORDER BY random()` from `cmap.decision_record` for that function.

| Date (EST) | Function | Records extracted | Sampled | Correct | Result |
|---|---|---|---|---|---|
| _pending_ | | | | | not yet run |

## Current state

Flag **off** in production. `/decisions` and `/map/decisions` work fully; `/answer` gets no precedents.
