---
summary: "Item journey coverage, sources, and gaps from idea to customer handover (#768 Task C)."
kind: plan
status: open
read-when: working on item journey stages, evidence, handoffs, or coverage gaps
---

# Item journey: idea to customer handover (#768 Task C)

Owner decision (2026-12-02): focus fully on how an item moves from idea to
handover to the customer. ERP order import is paused.

## Audit (2026-12-02, live company map)

367 current flows; 198 touch the item journey. Every one of 6,997 flow steps
cites evidence. Stage coverage (flows / distinct sources), from ClickUp,
email and meetings:

| # | Stage | Flows | Sources |
|---|---|---|---|
| 1 | Idea and concept | 89 | 3,420 |
| 2 | Design and artwork | 151 | 3,553 |
| 3 | Licensor concept approval | 164 | 3,653 |
| 4 | Customer pitch and selection | 72 | 3,097 |
| 5 | Costing and quote | 35 | 1,184 |
| 6 | Samples | 153 | 3,502 |
| 7 | Licensor sample / pre-production approval | 54 | 3,183 |
| 8 | Packaging artwork | 78 | 3,369 |
| 9 | Customer purchase order | 31 | 753 |
| 10 | Mass production at the factory | 122 | 3,080 |
| 11 | Quality check and audit | 78 | 1,464 |
| 12 | Shipment and handover | 100 | 3,277 |

Roles most often doing steps: QC staff, Licensing Manager / Coordinator,
Buyer, Factory, Designers, Production Coordinator, Licensor, Sourcing.

## Gaps

1. No single source describes the whole chain; handoffs between stages follow
   the usual order of work, not a cited handoff record.
2. Closed 2026-12-02: DesignFlow PLM design and licensing records are
   connected (popcre/shared-db#7422, Albert's OK 8:34 PM EST). The design and
   both licensor-approval stages cite a DesignFlow record source first.
3. ERP order, production, milestone and shipment rows return 0 to Oracle
   (read rules parked), so back-half stages have descriptions, not records.
4. Costing and purchase-order stages are thin (under 40 flows each).

## Plan

1. Done: `brain/item_journey.py` builds one 12-stage journey from current
   flows: stage order, roles, next handoff, cited sources, named gaps.
2. Done: answers to "idea to customer" questions lead with the journey, cited.
3. Done: `/map/flows` shows the journey above observed reality.
4. Done: `brain/extract/designflow_journey.py` (job `designflow_journey_sync`,
   every 6 hours, `DESIGNFLOW_JOURNEY_SYNC_ENABLED`, default on) stores one
   record summary per stage from DesignFlow items, licensing status, licensor
   feedback and licensing milestones; the journey cites it first.
5. Next, when ERP read rules go live: add order records to stages 9–12.
