---
summary: "Resume Oracle #768 after the product journey tool plan debate."
kind: handoff
status: open
read-when: implementing issue 768 after the four-tool plan revision
---

## Goal
Trace products through departments and outside partners with evidence for every reported handoff.

## Owner
The next Oracle implementation session owns execution on https://github.com/u2giants/theoracle/issues/768.

## Landed
The four-tool plan and two-round debate landed in https://github.com/u2giants/theoracle/pull/783. Planning is complete.

## Starting point
Read STATUS in https://github.com/u2giants/theoracle/blob/main/plan_context_layer_and_messy_stream_brain.md. Reconcile the issue and latest main before taking the first open step, currently 1.1.

## Decisions
PM4Py checks step counts, OCPA reconstructs order-line journeys, Splink evaluates candidate matches offline, and bpmn-js displays evidence-backed handoffs.

## Avoided dead ends
Do not infer fulfillment across orders sharing a vendor or SKU. Keep model comparisons off the live answer path. A proposed identity match never merges records.

## Dependencies
Follow the ordered plan. Shipment and order-line evidence must identify actual allocations. Phase 9 requires a qualifying slice before implementation.

## Verification
Run each step’s named tests. Verify one real journey through two departments and an outside party, with cited handoffs. Keep private source records outside GitHub.

## Remaining work
Implementation and live proof remain open on #768. Record coverage and missing evidence there. No product behavior was delivered during planning.
