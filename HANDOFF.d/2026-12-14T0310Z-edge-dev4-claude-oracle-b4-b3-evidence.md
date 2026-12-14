# Oracle #768 — B4 receipt/journey and B3 thread changes (handoff)

## 1. Goal
Plan steps B4 (receipt and full journey verified separately) and B3 (attachments and changing conversations) in [plan_oracle_evidence_refactor.md](https://github.com/u2giants/theoracle/blob/main/plan_oracle_evidence_refactor.md) under issue [#768](https://github.com/u2giants/theoracle/issues/768). Read the plan STATUS rows B3/B4 first.

## 2. Done and live (verified)
- 12-stage proof, ClickUp status steps, packaging = licensor packaging approval (#1431, #1484).
- Per-line dispatch from Coldlion `ship_qty` (#1493; quote fix #1534), brain 26d8cb3b. Live 4:43 PM EST 2026-12-13: 5 pilots, 120 lines = 45 full, 6 partial, 69 unproven. 65 of the 69 have no shipped quantity yet, and 4 fall outside the 365-day sync window. No line has a shipped quantity without an aligned invoice. Evidence: [#768 comment](https://github.com/u2giants/theoracle/issues/768#issuecomment-7680941222).
- Description-based candidate links (#1517, brain 07067647): these appear only on unknown stages and never count as evidence. Pilot DYNX01 has one idea candidate at 0.6.
- Receipt mapping is pre-built behind `customer_receipt_enabled` (off), in [customer_receipt.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/extract/customer_receipt.py) (#1497).
- B3 slice 1 (#1527, brain 2d1e4f6d, released 5:23 PM EST): `cmap.intake_thread.input_digest`, [reopen.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/reopen.py), and compare-and-set in the gate's `_save_verdict`. Test: `tests/test_intake_gate.py::test_reopen_and_reject_stale`.
- shared-db grants are live: RFQItem/RFQVendor (#7659) and order_history_component (#7662). OPS-3 POD belief recorded (popcre/shared-db #7674).

## 3. Open, in priority order
1. **B3 live proof.** At 5:33 PM EST one email thread had a digest. Read-only, query `cmap.intake_thread` for `input_digest IS NOT NULL` and for threads that went `dropped` → `pending` after a later collect. Then check the gate run logs for the `stale` count. Update the B3 STATUS row and #768.
2. **Owner fact (10:01 PM EST 2026-12-13): "Coldlion bills customers only after proof of delivery arrives."** This conflicts with the plan rule "Never infer delivery from invoices" and with OPS-3. Do not change code until the plan owner amends the rule. Questions to settle: per line or per order, how partial invoicing works, and the exceptions. A proposed weaker basis, "delivery implied by billing rule", is in the private B4 handover.
3. **Costing evidence:** wire `plm."RFQItem"`/`"RFQVendor"` (quote_date) into the costing stage in [item_trace.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/item_trace.py). The grant is live.
4. **B3 attachments** (not started; mail has no attachment handling). Build per plan §B3 and the proof rows `test_mail_files.py::test_isolate_untrusted_content` and `::test_revision_and_copy_access`. This is large: give it its own session.
5. **381 misfiled messages:** oracle-b1 measured 0 in-window under another thread at 3:29 PM EST. The cause (stored vs current Graph conversationId) is untested.
6. **Receipt** is externally blocked on Coldlion's Receivings endpoint (expected late Dec 2026 or early Jan 2027). The current API v1.5.1 has no POD or attachments; `/receiving` is EDI 943 warehouse receiving.
7. A2 pilot references are not issued, so B4 cannot close.

## 4. Rules that bind this work
- No deploy, drain or restart yourself; release slots come from the release owner (oracle-b1 or its successor).
- Production is read-only. Secrets come only from 1Password `vibe_coding` through op_run.
- Non-raw references only: users never see mailboxes or emails.
- Never contact the independent auditor about expected answers, and never read sealed A2 references.

## 5. Tried and failed
- The first #1527 test patched the batch path, but with fewer than about 20 threads the gate uses the sync path. Patch `gate._gate_sync_one` instead.
- In tests that pass `conn=object()`, `build_item_trace` must also stub `find_candidates`.

## 6. Private material
The private B4 handover (owner facts, POD design, billing-fact implications) sits in the private evidence folder `oracle-private/evidence-refactor/B4/b4-handover.md`, alongside `description-linking-design.md`.

## 7. Verify
Live endpoint `/item-journey/{n}` with the brain token (1Password). Pilots: MTC6XSWMD01, MTC6XMVSP01, MTC6XDYNX01, MTC6XDYTS01, AA166MSFSH05.

## 8. Workspace
All PRs merged. Two local shared-db worktrees (`shared-db-wt-oracle-shipqty`, `shared-db-wt-oracle-rfq`) could not be removed because their files are locked. Their branches are merged, so they are safe to remove later.

## 9. Retention
Delete this file once items 1–3 are done and B4/B3 STATUS reflect them. Items 4–7 move to their own owners.
