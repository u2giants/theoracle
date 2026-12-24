---
summary: "Independent auditor's A2 registration for #768: measured source coverage, sample design, quotas, draw algorithm, seed commitments and live-window feasibility. Counts only."
kind: plan
status: open
read-when: "Building the Oracle acceptance evaluation, its selection mode or gate, or checking what evidence sources actually cover."
---

# Oracle acceptance: independent registration

Owned by the independent source auditor under [the evidence refactor plan](../../plan_oracle_evidence_refactor.md) (A1, A2, E1). Private records, seeds, labels and selected cases are not in this repository. Registered 2026-12-13, 12:10 AM EST, before any case was selected. A2 stays open.

## Measured production source coverage (2026-12-12 to 13 EST)

Counts were read from production. "Source checked" says whether the original system was also read.

| Source | Collected | Source checked | Gaps found |
|---|---|---|---|
| Exchange mail | 47 rostered mailboxes, one domain, 90-day backfill; 55,719 message rows, 8,718 withdrawn, 1,750 dropped | One mailbox only: 10,151 of 10,153 eligible messages since 2026-09-10 were captured | 2,552 of those 10,151 are marked withdrawn although the mailbox still holds them outside Junk and Deleted; cause not established. Only the new part of each reply is requested; no mail attachments. Other 46 mailboxes unverified |
| ClickUp | 22,550 task captures; 28,977 message rows; about 16,700 attachments ready | 22,589 tasks in the source (2018-03-23 onward) | 39 fewer captures than source tasks (not reconciled task by task) |
| Teams chats | 25,733 messages since 2026-08-25, 47 partitions | No | Chats only. Channels are out of scope (owner ruling below) |
| Meetings | 26 transcript candidates: 1 ingested, 19 waiting, 6 failed | No | Effectively not covered |
| ERP orders | 1,481 order documents, 679 withdrawn | 61,332 sales order lines, 2019 to 2026-12-10 | Latest 365 days only is synced (configuration) |
| Factory orders | used for stage dates | 3,710 orders; 655 with arrival dates | 0 have an actual ship date; 0 of 25,157 lines record a shipped quantity; production tracking table is empty |
| DesignFlow licensing | 3,035 documents | 16,568 licensing status rows | Sample and sample shipment tables are empty |
| SharePoint, OneDrive, carrier, warehouse | none | Not applicable | Not collected |

**Customer receipt.** No structured system read here records that a customer received goods. No collected ClickUp attachment has a proof-of-delivery or bill-of-lading file name. A loose wording search over captured mail matched 71 threads, which is not proof. Invoices and pick tickets do not count. The delivery quotas (8 of 10, 32 of 40, and 40 of 50 live) therefore cannot be shown to be achievable until a receipt source is identified. The quotas are not lowered.

**Amendment, 2026-12-14 EST (owner).** ColdLion, the ERP, bills each order line only after that line's proof of delivery arrives. An invoice line, net of reversals, is therefore receipt evidence, superseding "invoices do not count" above (pick tickets still do not). The invoice date is not the delivery date, and a missing invoice does not show non-delivery. The auditor has not yet matched invoices to the ranked histories.

**Amendment, 2026-12-16 4:48 PM EST (auditor).** The receipt source is now in the shared POP database: ColdLion's inventory transaction ledger (`dflow_prod.coldlion_inventory_transaction`, loaded 2026-12-16 2:16 AM EST, transactions through 2026-12-15). It holds 67,511 invoice rows (66,993 tied to a sales order and customer, with quantities) and 2,239 invoice reversals; its 17,733 "Receive" rows are inbound warehouse receipts with no customer and earn no credit. Under the 2026-12-14 amendment, invoiced quantity net of reversals per sales order and item is the receipt quantity. The ColdLion customer-receivings API is no longer a prerequisite for the delivery quotas. The Oracle database itself has no receivings tables.

**Pilot histories, 2026-12-16 (rule `a2-hist-pilot-1`, sealed privately).** The auditor walked the committed pilot review order, skipping histories that share an order with an earlier pick or have no factory order (no documented external party), and classified each by invoiced quantity net of reversals against due quantity (ordered less cancelled) on every order. Fill order: one missing-receipt control, one partial, then delivered until 8, stopping at 10. Result: 9 histories, 8 delivered in full (every order exactly matched) and 1 partial (two orders delivered, two not invoiced), 150 later candidates skipped with reasons recorded. Shortfall: no pilot-window candidate lacks all invoices, so the missing-receipt control is unfilled; it is not replaced by a weaker case. A complete 12-stage journey is not independently established because sampling and stage records are absent. Sealed record SHA-256 `01bac61625e5826822ba0df10dc1a8837a48ee6fb3368441d31d9857ac9cc000`.

**Pilot shortfalls audit, 2026-12-17 9:59 PM EST (independent auditor, written coverage gaps).** All four registered pilot shortfalls were checked exhaustively against sealed reserves and original records (shared database read-only on port 6543, ColdLion ledger current through 2026-12-17 with 67,540 Invoice and 2,239 Invoice-REV rows, plus raw mail, Teams, and ClickUp captures; no Oracle answers, graph, or extractions read). No quota is lowered and no pass is awarded for any gap:

- **Missing-receipt control (pilot histories): written coverage gap.** Across all 159 eligible multi-order pilot-window items (even ignoring order-sharing exclusions): 153 delivered, 6 partial, 0 missing. Across the remaining 188 single-order post-exclusion pilot-window items (347 total; single-order items fail the multi-order rule): 0 missing. Zero post-exclusion pilot-window items (0/347) lack invoices.
- **Complete 12-stage journey (pilot histories): written coverage gap.** Across all 159 eligible pilot items (and all 9 selected): DesignFlow item headers match 159/159 (9/9) with 0/159 populated licensing or sample dates; licensing status matches 18/159 (1/9); structured sample rows match 0/159 (0/9) and sample approval/shipment tables hold 0 rows globally; RFQ costing rows link to 0/159; factory order lines hold 0/159 actual ship dates or moved quantities; milestone schedule matches 0/159 (and globally 0/424 have actual dates for mass production start/complete or QC inspection); production tracking, QC photo, and shipment tables hold 0 rows globally. Raw documentary captures for the 9 selected items hold 0–5 messages and 0 ClickUp process captures for 8/9 items, and for the remaining 1/9 cover a later reorder without QC inspection or factory production-completion proof for its invoiced pilot orders.
- **Missed inspection (pilot questions): written coverage gap.** Sealed 434-family inventory (247 eligible) contains 0 missed-inspection families. Targeted searches across raw ClickUp process captures (0 hits) and raw mail/Teams captures (English and Mandarin; 10 regex hits and 3 direct-phrase hits inspected) found 0 confirmed answered missed-inspection business questions (matches were routine advance inspection notices, circular notices, or pre-inspection contact checks).
- **Split order (pilot questions): written coverage gap in sealed pilot 40; recoverable in unseen/supplemental draw.** Sealed 434-family inventory contains 0 genuine split-order families (the sole excluded item tagged `x:split_order` asked about splitting design work between staff rather than splitting an order; no reserve qualifies). However, broader raw mail captures outside the partial Dec-13 collector sample (including the C3 historical backfill) contain 20 multi-message split-order/split-quantity threads, including genuine answered business exceptions. Under the no-hand-picking and no-seed-reroll rules, the sealed pilot 40 keeps `x:split_order` as a written coverage gap; an expanded seeded draw before exposure can cover `x:split_order` for the 160-question unseen/supplemental assessment.
- **Downstream gate impact:** With these four written gaps, `brain/eval/gate.py::check_manifest` fails on non-empty pilot `shortfalls` (`x:missed_inspection`: 1, `x:split_order`: 1) and `brain/eval/metrics.py::delivery_quota` returns `incomplete` on 9/10 pilot histories without a missing-receipt control, preserving the rule that gaps cannot pass.

## Source-side count (2026-12-13, since 2026-09-10)

Read in the live brain from Microsoft Graph and ClickUp; counts only, result SHA-256 `b311fab93303a586d9509a54c6909c0767d0c75ea01e8f04b25029210e69abb2`. The run is incomplete.

- Mail: 39 of 47 rostered addresses read in full; 8 have no mailbox found. 48,597 unique messages (126,612 mailbox copies; 23,972 copies carry attachments). No message-by-message comparison with captured copies, so no capture rate.
- Teams chats (rerun): 1,459 of 1,596 read in full since 2026-09-10, 137 refused. 49,918 messages from people and 9,955 from apps and bots, against 25,733 captured since 2026-08-25: capture holds about half.
- Teams channels: not applicable (owner ruling below); the refused channel lists are not a gap.
- Weekend check (EST): mail 1,085 on Friday 12-11 and 59 on Saturday 12-12, against 51 on Saturday 12-05. The quiet of 12-12 is a normal Saturday.

## Population and families

- History register: every item with an order line created 2025-10-01 to 2026-09-30 and not fully cancelled: 1,489 families, 32 customers, 2,574 lines. Ingestion by Oracle is not a condition.
- A history is one item. Before splitting the inventory or excluding candidates, group items transitively by shared sales orders and factory orders, including through items that will never be selected. Assign each connected group to at most one partition, including across snapshot and live. When a group spans both windows, only eligible items in its assigned window may be drawn. Report any resulting shortage. Two selected histories within a partition may not share an order.
- Windows: pilot = first order before 2026-04-01 (1,184 items before eligibility checks); fresh = on or after (305 items before eligibility checks). A pilot item must have multiple distinct orders with documented involvement from at least two departments and one external party.
- The five A1 rehearsal products (frozen in the implementation lead's private manifest) are excluded before the draw, together with every item in their connected groups. That removes 857 of 1,489 items (one group alone holds 787), leaving 347 in the pilot window and 285 in the fresh window. The draw input with these exclusions has SHA-256 `0a5cd6a3b57006c65d4dd4a755d16a6f52eb5c8dc2eee8fa487805a6b51c0137`; the sealed inventory is unchanged.
- The auditor's records for the five are sealed (SHA-256 `6447b97ff263955678473359390652f65f589ba35813bfd569222160d609ca67`). Both planted-error checks passed on 2026-12-13: the auditor, with its records sealed first and without opening the swap records, found one altered stage label and then one order line filed under the wrong product.
- Review order is fixed from the committed seed: 159 multi-order candidates in the pilot window and 285 in the fresh window. Ranked list SHA-256 `70aba6977f1a73ad9b7a1f6a474f79a35e21008929165aaf95b9178456632541`. No history is selected until it is adjudicated.
- Median order to first invoice is 56 days, 90th percentile 120.

## Groups and quotas (fixed before selection)

Departments seen active in the user directory: design and licensing project management, production and quality, sales, sourcing, one licensing manager. No logistics role exists; logistics stays registered and a shortfall is a coverage gap. Chinese text appears in 2,515 captured threads. Spanish appears only in weak markers (161 messages) and stays registered until an inventory shows otherwise.

160-question unseen partition, 32 per category (workflow, exceptions, quantities and dates, cross-department patterns, missing or conflicting evidence):

| Department | Questions | Exception-heavy |
|---|---|---|
| Design | 28 | 12 |
| Licensing | 24 | 10 |
| Sourcing | 24 | 10 |
| Production | 28 | 12 |
| Logistics | 20 | 8 |
| Quality Control | 18 | 8 |
| Sales | 18 | 8 |

Languages: English 118, Mandarin 32, Spanish 10. Intersections: Mandarin Sourcing and Mandarin Production at least 10 each. Every registered group needs at least 10 families, at least max(3, 30% rounded up) exception-heavy, and at least one rankable action case among them.

40-question pilot: 8 per category, at least 16 exception-heavy. The live draw repeats both partitions.

Exception types, each at least twice in the 160 and once in the 40: reversed approval, late approval, missed inspection, conflicting ship dates, split order or quantity, partial shipment, return, cancellation, unresolved handoff.

Histories: 10 pilot and 40 fresh. Positive receipt at least 8 and 32; at least one missing-receipt control and one complete journey in each; partial, split and returned shipments across each assessment; one delivered case with a documented evidence gap. Receipt status is unknown at registration, so the auditor adjudicates candidates in ranked order and fills quotas in that order. An unproven status fills no positive quota.

## Question register: design and measured feasibility

Source: question-like messages written by staff, read straight from mail and Teams, credential-screened, sampled in a fixed digest order, text encrypted to the auditor. Two preliminary runs on 2026-12-13 are combined: 838 messages in 427 conversation families (combined file SHA-256 `920299926a106ade5a2ae402751193528f47dbd321add7dac66621d09b35a695`). Both were partial (about 17 of 39 mailboxes in full; 1,060 chats reached, 439 not). Staff who hold both Quality Control and Production roles count under both; the primary department is assigned at adjudication. The inventory is not sealed until the owner has reviewed the question set.

Rules, fixed before selection:

- The unit is the conversation family. One family gives at most one question in the snapshot and none in another partition.
- A candidate is eligible only if it asks a business question that original records can answer or show to be unanswerable. Greetings, rhetorical and purely social messages are excluded, with the reason kept.
- The auditor assigns category, exception type and exception-heavy status from the original records. The collector's keyword and language flags only order the search.
- Messages in the A1 email replay are excluded by message digest once the lead supplies the digests; rehearsal products are already excluded.
- Seal the inventory digest, then generate the seed, draw with `draw.py`, and adjudicate in ranked order. An ineligible case gives way to the next same-group reserve.
- Reference priorities are written for each selected exception, cross-department or advice case before any candidate answer is seen.

Families found so far (upper bound, before eligibility checks):

| Department | All | With an exception keyword | Mandarin | Spanish | Unseen + pilot need |
|---|---|---|---|---|---|
| Design | 83 | 55 | 5 | 13 | 28 |
| Licensing | 47 | 37 | 4 | 2 | 24 |
| Sourcing | 65 | 46 | 9 | 0 | 24 |
| Production | 120 | 83 | 29 | 12 | 28 |
| Quality Control | 90 | 63 | 18 | 12 | 18 |
| Logistics | 122 | 92 | 47 | 0 | 20 |
| Sales | 51 | 30 | 2 | 0 | 18 |

The need column is the 160-question share only; the 40-question pilot adds to it under its own category quotas. A family can count under more than one department.

Feasibility, stated plainly:

- Mandarin Sourcing has 9 families against a floor of 10, before any eligibility check: not yet achievable.
- Mandarin in Sales (2) and Licensing (4) and Spanish in Sourcing, Logistics and Sales (0) are thin or absent. No floor is registered for those intersections; the gap is reported, not filled by translation.
- Overall Mandarin (71) and Spanish (28) families exceed the floors of 32 and 10 only if most survive checking. Spanish detection is weak and unverified.
- Reversed approval matched no candidate, and split order (6), partial shipment (7) and cancellation (8) are rare. Keyword screening is imprecise, so these need a targeted search of original records before being called absent.
- No floor is lowered.

## Reference priorities

Each exception, cross-department or advice question gets the four reference fields of the plan (decision and objective, leading driver with alternatives and arithmetic, first action with accepted equivalents and tie rule, or the missing evidence and next check), written from original records before any candidate answer. Ties are recorded in advance. Affected orders or units rank drivers; where impact cannot be compared, the case is registered as uncertain.

## What an answer may show (owner ruling, 2026-12-13)

"users should not see mailboxes or individual emails. they're supposed to be able to interact with the 'Brain' of the system."

References, delivery evidence and acceptance criteria therefore judge Brain answers that cite non-raw evidence: date, system, party role and the fact established. The auditor keeps original records and exact supporting spans privately and checks each cited reference against them. An answer that shows a mailbox or an individual email fails, even when its facts are right. A correct reference that cannot be traced privately to an original record does not count as proof. Where the plan or an earlier wording expects a reader to open the original record, this ruling governs for email; how it applies to other raw messages is the implementation lead's to settle with the owner record.

## Owner rulings (2026-12-13)

- Teams channels, about 8:14 AM EST: "we don't out anything in Teams Channels" (read: put). Channel coverage is not applicable.
- Questions, same time: no approver contact "until all the email and clickup data and Teams chats have been ingested, organized, processed, and analyzed and i check it. so far we've never gotten good questions out of this system". The owner reviews the question set himself first. Candidates may be collected and screened privately; the question inventory is not sealed and no seed is generated until that review.

## Draw

[`draw.py`](draw.py), algorithm `a2-draw-2`: rank by SHA-256 of seed, a zero byte and the family id. Fill the most constrained quotas first, breaking quota ties by registered order. For each quota pick, prefer candidates that cover the most unmet quotas, breaking candidate ties by seed rank. Keep ordered reserves and exclusions and report shortfalls. Copy the preceding draw's cumulative `locked_links` output into the next partition's spec. Check: `uv run --no-project --with pytest pytest test_draw.py` in this folder. The implementation lead owns the selection mode and manifest gate in the brain's evaluation code.

The evaluator needs the sealed draw, its digest, the revealed seed and the exact
inventory bytes before it answers a selected question. Manifest `tags` are
keyed by selected family ID. Each tag identifies a distinct approved
`question_id` and supplies its `groups`, `exception`, `decision` and `partition`.
Use `pilot` for a 40-question rehearsal. For a final run, mark the 40 pilot and
160 unseen families individually and mark any additional families `supplement`.

Record the `auditor` and `implementers` in the manifest. Freeze `references` and
`histories` together under `references_sha256` using the same canonical JSON
encoding as the manifest digest. Key each decision reference and each history
by its approved `question_id`. Each history includes the existing product,
cohort and receipt labels and an `expected_reconstruction` that names the target
lines, quantities and evidence gaps. The evaluator grades each reconstruction
from the answer produced during the run. Set the existing evaluation spend cap
for the whole assessment, including separately answered histories and supplements.

| Draw | Inventory SHA-256 | Seed SHA-256 commitment |
|---|---|---|
| Product histories | `ed23304448cf918f4516662db5e91834c5c915dcb950d68fb9ca0f3e30660241` | `ff5d3cdc63f478bc96a092294548e3e5eec21032d24f79e6f2711ffc27de04fa` |
| Questions | `b09564b1278a50026d2d01ad9391528faffda8b724729a1cfd118791d4e029c6` | `dc728ea488a794426fd15b08f4a8f83749e949f3c04e8fae9705a1cb010f196d` |
| Live (L1) | sealed at window close | not generated |

## Live window

Opens 24 hours after the release under test is verified deployed and closes 90 days later. Eligible records are those created or updated inside it, from families absent from the snapshot sets. Counts are checked at close; a shortfall registers a later disjoint window before any answer is opened. Questions for the window are collected by the same job run at window close over the window's dates, keeping only families absent from the snapshot; the weekly yield of eligible questions is unmeasured until adjudication starts, and a group that falls short registers the later window. Delivery histories use the ColdLion invoice ledger (amendment 2026-12-16).

## What still keeps A2 open (2026-12-13)

| Element | State |
|---|---|
| Sample design, group minimums, exception quotas, draw and live algorithms | Registered above |
| Delivery cohorts (10 pilot, 40 fresh) | Pilot adjudicated 2026-12-16: 8 delivered + 1 partial. Pilot shortfalls settled 2026-12-17 9:59 PM EST as written coverage gaps: missing-receipt control 0/159 eligible (0/347 post-exclusion pilot window); complete 12-stage journey 0/159 eligible (structured stage/sample/RFQ/QC tables absent or unlinked; documentary records incomplete). Fresh 40 not adjudicated |
| Question inventory and its seed | The 306-question draft was rejected by the owner 2026-12-17 and withdrawn. Rebuilt the same day by the auditor from each original conversation (who asked whom, why, what came back, which function owns the answer): 434 families, 247 eligible (a real business question that was answered or decided in the records). Sealed 2026-12-17 11:29 AM EST (inventory sha256 b09564b1…e029c6, seed commitment dc728ea4…f196d); pilot draw replays identically (re-verified 2026-12-17 9:46 PM EST by fresh independent auditor); 5 items replaced before exposure for missing answers (logged). Pilot 40: 8 per category, 20 exception-heavy. Pilot shortfalls settled 2026-12-17 9:59 PM EST as written coverage gaps: `missed_inspection` 0/434 sealed and 0 confirmed in raw originals; `split_order` 0/434 genuine in sealed inventory (20 multi-message raw mail threads exist outside the Dec-13 collector sample for future unseen/supplemental draw). Owner review of the 40 in progress |
| Decision references (sealed priorities) | Pilot answer key sealed 2026-12-17 (sha256 76fd1bf4…f09f1b8); every quoted span verified against its source; 11 items below 0.6 confidence with gaps listed |
| Live-window feasibility | Histories feasible from the ColdLion ledger (2026-12-16); question candidates measured above, eligible yield not yet known |
