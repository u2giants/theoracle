# Oracle #768 — B4 proof-of-delivery from billing, B3 reopen proof (handoff)

Status: all code committed, merged to `main` and live (brain 55f48eb6, 12:36 AM EST 2026-12-14). Nothing unpushed. Supersedes `2026-12-14T0310Z-edge-dev4-claude-oracle-b4-b3-evidence.md` (deleted here under the AGENTS §3a successor rule; every open item is carried below).

## 1. Goal
Plan steps B4 (receipt/journey) and B3 (changing conversations) in [plan_oracle_evidence_refactor.md](https://github.com/u2giants/theoracle/blob/main/plan_oracle_evidence_refactor.md), issue [#768](https://github.com/u2giants/theoracle/issues/768). Read the B3/B4 STATUS rows first.

## 2. Done and live (verified)
- Owner rule recorded Settled in popcre/shared-db OPS-3 (popcre/shared-db #7678): Albert, 10:01 PM EST 2026-12-13, "Coldlion bills customers only after proof of delivery arrives." Plan B4 rule amended narrowly (#1599).
- [item_trace.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/item_trace.py): an aligned Coldlion invoice gives a line `delivery_status = "pod_received"` with the billed quantity only; never received-quantity proof, no A2 receipt credit, never completes a chain (#1599). No invoice → `unknown`. Invoice with net shipped ≤ 0 → `unknown` (#1627).
- [order_history.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/extract/order_history.py): `order_history_sync` job payload accepts `{"force": true, "orders": [keys]}` (#1630, #1631).
- Live proof: 5 pilots on brain dd09c2ca → 54/120 lines pod_received, 0 received quantities verified, end_to_end false. Forced scoped re-sync job 16a28290 (12:37–1:18 AM EST 2026-12-14) → line EDGEHOME-7127814#4 now reads `unknown`.

## 3. Open, in priority order
1. **B3 late-reply reopen live proof (owned, waits on Monday 2026-12-14 mail).** Read-only via Supabase MCP (never the session pooler): `select id, verdict, gate_reason, input_digest from cmap.intake_thread where verdict='pending' and input_digest is not null and gate_reason is not null;` A row = a dropped thread reopened by a later reply. Last check 10:08 PM EST 2026-12-13: 0 rows. Also check gate run logs for a non-zero `stale` count. On success update the B3 STATUS row and comment on #768.
2. **Costing from RFQ — blocked on Albert.** `plm."RFQItem"` (6,783 rows, styles like MQZ00-1611) has no link to DesignFlow item numbers (source_item_id never set, 0 matches, no bridge table). Question with Albert via the coordinator: where is the final item number recorded against a quote? Do not build until answered. MQZ00-xxxx is an RFQ number, not an item number.
3. **Albert's open question:** does Coldlion bill per order line after that line's POD, or per whole order? Per-line logic stands meanwhile; change only on his answer.
4. **B3 attachments** — owned by the oracle-b3 session, not this workstream.
5. **Receipt** — pre-built behind `customer_receipt_enabled` (off); externally blocked on Coldlion's Receivings endpoint (late Dec 2026 / early Jan 2027).

## 4. Dead ends
- Supabase MCP is read-only; writes use the transaction pooler port 6543 (prepare_threshold=None), password from 1Password `vibe_coding`.
- Brain MCP direct tool names return "unknown tool"; call capabilities through `invoke_tool`.
- The 652 zero-net invoice lines are mostly outside Oracle's 365-day window; only 1 in-window line was affected.

## 5. Rules
Never deploy the brain; ask the release coordinator. Never merge on red. Times in EST.
