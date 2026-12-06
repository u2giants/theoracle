---
summary: "Open: write a new Oracle test-question set once the email/Teams/ClickUp backlog is processed (#768, owner ruling 2026-12-03)."
kind: handoff
status: open
---

# Handoff — new test questions after the backlog clears (#768)

## 1. Goal
Replace the 45 current eval test questions with a new set that reflects what Oracle now knows about the idea-to-customer item flow. Owner ruling, Albert, 2026-12-03 8:30 PM EST, exact words: "i want to redo the test questions after the system has a better idea of what's going on. which means processing all the emails and teams chats that are coming in as well as the clickup activity" (recorded: https://github.com/u2giants/theoracle/issues/768#issuecomment-7397910657).

## 2. Current state (2026-12-06 2:19 PM EST)
- Not started. Trigger not yet met when last measured.
- Unread email/Teams sources (`cmap.source` origin email/teams_chat, read_state not in read/skipped): 1,149 (12-03 8:53 PM) → 1,545 (9:54 PM) → 2,377 (10:43 PM) → 1,576 (11:16 PM) → 1,542 (11:46 PM EST). Not re-measured since.
- OpenAI batch waits for the email/Teams relations step may run up to 24 h (owner choice, PR https://github.com/u2giants/theoracle/pull/914); throughput raised in PR https://github.com/u2giants/theoracle/pull/928 and a sorting-concurrency setting (7 workers, 12-03 10:45 PM EST).
- ClickUp: status history for 13,278 of 13,303 tasks loaded (PR https://github.com/u2giants/theoracle/pull/897).
- Department heads are NOT to be asked to approve the old 45 questions. Quality check #546 stays red by design until the new set exists.

## 3. Done in this session
- Step 3.2 authority rules: 9 rules entered live via `POST /authority-rules` (PR https://github.com/u2giants/theoracle/pull/880, merged). ERP origin `order_history` ×8 for invoice/sales order/purchase order/production order/shipment concepts and finance-accounting/logistics-shipping functions; `designflow` ×3 for product-design-development and licensing.
- Started and steered the clickup-full-load, fix-failed-reads and widen-mailboxes sessions.

## 4. Open tasks
1. Wait until the unread email/Teams count is falling steadily and near zero (target under ~2% of email+Teams sources, with no batch older than 24 h).
2. Then draft a new question set grounded in the idea-to-customer flow (design → licensing approval → sampling → production → shipping → customer), sorted by department, using the existing draft route `POST /eval/drafts` (admin) — see https://github.com/u2giants/theoracle/blob/main/docs/verification/context-layer-step-5-5-eval-approvers.md.
3. Retire the 45 old questions through the app's own eval routes (no SQL).

## 5. Exact next action
Re-measure the backlog (read-only query in section 2). If not near zero, report the count on #768 and stop; if near zero, start task 2.

## 6. How to verify
`/map/eval` on https://oracle.designflow.app shows the new questions per department, old ones retired; counts only posted on #768.

## 7. Constraints
No private names/rows on GitHub. Production writes only via the app's admin routes (admin calls: `x-brain-token` from 1Password `vibe_coding` item "Oracle Brain shared token" via op_run, plus `x-user-id` of an active admin). Staff review stays last. Never touch the OpenRouter guardrail.

## 8. Tried and failed
None for this task. Context: the backlog grew after new mailboxes were added (inflow outran a 2-worker sorting stage) until concurrency was raised.

## 9. References
Issue https://github.com/u2giants/theoracle/issues/768 · plan https://github.com/u2giants/theoracle/blob/main/plan_context_layer_and_messy_stream_brain.md · coordinator handoff https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-02T1705Z-edge-dev3-claude-close-nested-768-phase9.md
