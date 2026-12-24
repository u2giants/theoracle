---
summary: "Phase 9 evidence for order history ingestion, process conformance, and the flows view."
kind: proof
status: current
read-when: checking Phase 9 process reality and conformance verification
---

# Context layer Phase 9: process reality, conformance, MCP #10, flows view

Issue #768, plan `plan_context_layer_and_messy_stream_brain.md` Steps 9.1 and 9.2.
Written 2026-12-02 9:30 AM EST. Counts only: no customer, factory, licensor or
staff names, no order numbers, no SKUs.

## 1. Read access (gate input)

- Owner approval, Albert Hazan, 2026-12-02 8:15 AM EST: "Yes, grant read access".
- popcre/shared-db#7378 (claim) and PR popcre/shared-db#7379: SELECT for the
  existing read-only role `oracle_directory_reader` on 7 tables only (sales
  order lines, their pick-ticket and invoice references, production orders,
  production order lines, milestone schedules, licensing status) plus schema
  USAGE. No writes. Production is reached only by that repo's automatic
  promotion.

## 2. Ingest

- PR #860 (`992940c6`): job `order_history_sync`, default off.
- Links come only from identifiers on the same row: line part of order, line
  requests SKU, pick ticket fulfills line, invoice bills line, customer placed
  order, and line allocated to production order only when the line itself
  names that production order and the number is unique. A shared customer PO
  or SKU never links two orders.

## 3. Phase 9 gate

Gate: at least one (object type, function) slice with 30 or more complete
cases and either 14 days of coverage or a full export.

Real-data dry run (local database, read-only source, 2026-12-02 8:40 AM EST):

| Slice | Cases | Complete | Span (days) | Full export | Meets gate |
|---|---|---|---|---|---|
| order | 801 | 382 | 364 | yes | yes |
| order_line | 2,543 | 2,225 | — | yes | yes |

Events 7,424; object links 12,921 (part of 2,543; requests 2,543; placed
2,543; fulfills 2,090; allocated to production 1,746; bills 1,456).
Production numbers: section 6.

## 4. Step 9.1

- Migration `053`, `brain/process_mining.py`, worker job `process_mining`
  (default off), answer-path lines for qualified current snapshots only.
- Replay (offline, [`apps/brain/eval/process_tools/replay`](../../apps/brain/eval/process_tools/replay/README.md)): PM4Py 2.7.23.16
  (AGPL-3.0, diagnostic only, never in the image) and OCPA 1.3.4 (MIT).
  Synthetic fixture (split deliveries, shared customer and SKU, rework, tied
  dates, one incomplete order): 0 directly-follows differences over 8 edges;
  0 execution mismatches over 12 order-line executions (customer, vendor and
  SKU hubs removed before OCPA).
- Tests: `tests/test_process_mining.py` — all eight named plan tests plus
  `test_replay_counts_and_order_line_membership`.

## 5. Step 9.2

- `GET /process-reality`, admin `/conformance-rules`, hidden MCP capability
  #10 `get_process_reality_and_conformance` (`tools/list` stays at 5).
- `/map/flows`: reality toggle, coverage slider (50 / 80 / 100%), read-only
  bpmn-js diagram (watermark kept), ordered list, rework, rules with quotes.
- Playwright `map.spec.ts: journey diagram agrees with accessible evidence
  list` and the full map suite: 23 passed. Screenshot
  `apps/web/tests/__screenshots__/map/30-flows-reality.png` (synthetic data,
  adversarial label shown as plain text).
- PR #867 (`b0499c2b`).

## 6. Production

Checked 2026-12-07 9:34 PM EST. Counts only.

- Order rows readable: popcre/shared-db#7396 merged 2026-12-02 2:46 PM EST,
  production apply 3:09 PM EST (version `20261225160300`). `order_history_sync`
  has run 20 times since; `process_mining` runs after each import.
- Live gate ([#768 comment](https://github.com/u2giants/theoracle/issues/768#issuecomment-7503618381)): MET.

| Slice | Cases | Complete | Excluded/unknown | Coverage | Qualified |
|---|---|---|---|---|---|
| order · Sales & Customer Accounts | 797 | 377 | 420 | full export, 369 days | yes |
| order_line · Sales & Customer Accounts | 2,011 | 1,681 | 330 | full export | yes |

- Events 5,938 (line entered 2,011; PO sent to factory 1,581; left factory
  port 1,413; invoiced 923; arrived port 5; arrived warehouse 5).
- MCP capability #10 through `https://oracle.designflow.app/api/mcp/mcp`
  (`invoke_tool`): order slice qualified, 377 cases, 71 path variants,
  4 handoff edges with median and p90 hours, 2 rework loops, 0 rules defined
  yet so 0 rule outcomes and 0 quotes. Miner `process_mining:v1`.
- Web production deployment `032feca2`; `/map/flows` redirects to sign-in.
  Signed-in check 2026-12-07 9:49 PM EST: the page shows both slices with
  the same counts and handoff edges as the MCP capability.
- Missing evidence: port-arrival and warehouse-arrival dates are filled on
  only 5 of 1,413 shipped lines.
