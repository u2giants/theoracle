---
summary: Counts-only production verification and historical coverage for the ClickUp activity import.
kind: proof
status: current
read-when: Checking the ClickUp activity import coverage and production comparison for issue 768.
---

# ClickUp activity import verification

The closing census cut was 2026-12-04 08:10:56 AM EST. It verified 22,535 fixed census tasks and 6 later additions. All six additions have complete captured histories. [Oracle issue #768](https://github.com/u2giants/theoracle/issues/768)

## Capture coverage

- 22,541 tasks attempted, 21,527 complete histories, 1,014 incomplete histories, and zero untouched tasks.
- 4,203 first-pass exceptions retried. The later checks covered 372 histories selected from observed source evidence. A separate pass retried 68 browser timeouts.
- Among the incomplete histories, 705 had unconfirmed oldest boundaries, 152 had earlier observations that could not be confirmed when reopened, 143 had unsupported layouts or timestamps, and 14 had browser timeouts.
- Complete history coverage is 95.50%. The 98% target requires 22,091 complete histories, leaving a shortfall of 564.

## Production comparison

The read-only session-pooler comparison used the frozen capture and verified its publication through the Oracle application. The comparison was recorded on 2026-12-04 08:13 AM EST.

- 114,108 matched activity rows, including 60,954 status changes. 21,955 histories were traced to the verified source creation minute.
- Zero missing eligible rows, mismatches, key collisions, or unexpected activity rows in scope. 57 observations were held for identity clarification.
- In the original 13,299-task group, all 13,299 were attempted, 12,651 were complete, and 12,915 were traced to source creation. Production matched 74,523 activity rows and 40,021 status changes in that group. Zero missing eligible rows or mismatches.
- The earlier ownership check passed with zero claims.

Issue #768 stays open. The historical coverage requirement for process conformance remains open.
