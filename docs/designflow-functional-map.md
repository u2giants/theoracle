---
summary: "DesignFlow PLM six-service map: roles, lifecycle states, tables, Oracle 12-stage mapping and plan-ordered DesignFlow reads to add (#768)."
kind: living
status: current
read-when: "Adding or changing an Oracle reader of DesignFlow data, or reasoning about which DesignFlow record proves an item-journey stage."
---

# DesignFlow PLM functional map for Oracle

Read from the `develop` branch of the six `popcre/designflow-*` repositories on
2026-12-13 (docs and code, read-only). This is implementation evidence, not
business authority: business meaning comes from the POP Business Logic Library
(see [business-rules-in-oracle.md](business-rules-in-oracle.md)). Table names
are as the services' `config/table-schema-map.js` place them outside
production; production holds them in one schema (`dflow_prod`), which Oracle
reads through the shared database role `oracle_directory_reader`.

## 1. Services

| Service | Role |
|---|---|
| frontend (Angular) | All user screens: RFQ grid, item library and detail, licensing tracking, production tracking, sample tracking and offers, factory approvals, art pieces, standardized products, to-do queues, unmatched sales orders, lead-time calculator, admin editors (HTS, tariffs, stage lists, AI settings). |
| bff | Stateless proxy. `/api/<service>/*` goes to `core` (backend), `item_master`, `tracking` or `data_sync`, passing the user token and a service identity token. No database. |
| backend (`core`) | RFQ and costing, vendor quotes, customers, factories and vendors, factory approvals, standardized products, users and roles, notifications, HTS classification, packaging types. |
| item-master | Item library and item detail, licensing submissions and approvals on the item, product types, style review and SKU requests, customer selling, art pieces. |
| tracking | Production-order tracking and milestones, licensing tracking grid and reminders, lead-time templates, stage catalog, sample tracking and custody. |
| data-syncing | One-way copy from the ColdLion ERP into the shared database: items, item details, merchandise groups, seasons, production-order headers and details, vendors, prepack links. Nightly job about 2:00 AM EST plus a signed webhook for merchandise-group activity. Nothing is written back to ColdLion. No ClickUp integration. ColdLion receiving is not synced (its endpoint returns no rows). |

## 2. Lifecycle states (there is no single item status)

- **Item activity:** active, availability and discontinued flags on `plm.itemHeader` / `plm.itemDetail`. The item library shows display pills (Concept, In Design, Submitted, Approved, In Sampling, Production, On Shelf, Discontinued) derived from these and licensing fields.
- **RFQ step:** `dflow_prod.RFQItem.rfqItem_step` → `plm.RFQStep`. Enforced handoffs: to `@sourcing` (sales only, action `sales_sent_to_sourcing`) and to `px sent to sales` (sourcing only, action `price_sent_to_sales`); `@factories` stamps a timestamp. Every transition is logged in `dflow.item_workflow_action` (action, prior and new step, actor, time). Owners in `dflow.item_user_assignment`.
- **Vendor quote:** `dflow_prod.RFQVendor.req_status` 1 requested, 2 quoted; plus requote and archived flags; chosen vendor on `RFQItem.rfqItem_choosen_vendor`.
- **Licensing:** flag-and-date pairs on `plm.itemHeader` (`lic_concept_*`, `lic_sample_*`, `lic_prepo_approved/rejected`, `lic_order_placed`, `lic_brand_assurance_number`, sample shipping legs) and a dated history in `plm.licensingStatus` / `plm.licensing_status` whose values come from the `plm.LicenseFeedBacks` catalog: Concept and Packaging Concept submitted / resubmitted / approved / approved with changes / needs revisions / not approved; Pre-Pro requested, submitted, resubmitted, photos received, approved, approved with changes, needs revisions, rejected, internal approval. Order of transitions is not enforced by the server. Milestones in `plm.licensingMilestone`.
- **Style review:** `dflow.style_review` proposed → sent → in_review / waiting_missing → approved → sku_requested / sku_uncertain / sku_issued_elsewhere, or cancelled.
- **Product type:** `dflow.product_type` pending / approved / retired.
- **Production milestone rows** (computed on read from `plm.ProdOrderHeader`): Tech Pack Sent, Sample Started, Sample Photos Received, PPS, Buyer Approval, Material Arrival, Mass Production Start, Assembly, Mass Production Complete, Packing, QC Inspection, Shipping; each Complete, Delayed, Overdue or Pending by actual vs needed date. Needed dates count back from ship date. Catalog in `plm.stage_list` / `plm.stage` / `plm.stage_duration` / `plm.stage_dependency`; per-order progress in `plm.prod_stage_progress`.
- **Samples:** `dflow.sample` status machine (requested → shipped → Ningbo checked in/out → NYC checked in → sent to customer, and outbound/customer variants; on hold, damaged, approved, cancelled). Newer workflow layer `dflow.sample_workflow` (four workflow types; draft → confirmed → packed → shipped → received → delivered_reported / delivery_exception / cancelled; outcomes approved, rejected, kept on file, returned to factory, sent to customer, cancelled, disposed). Custody only in `dflow.sample_movement`. Sample QC is not released.

## 3. Where each domain lives

| Domain | Tables (key columns) |
|---|---|
| RFQ / costing | `dflow_prod.RFQItem` (FOB and landed cost, duty, freight, royalty, quantity, per-Incoterm sell price / margin / buyer target / buyer margin, step, chosen vendor, dates), `dflow_prod.RFQVendor` (quote amount, quote date, lead time, price terms, FOB country/port, status), `plm.RFQStep`, `plm.RFQItemStatus`, `plm.RFQContainer`, `plm.RFQWhse`, `dflow.item_workflow_action` |
| Customer selection | `dflow.item_customer_selling`, `dflow.customers`, `core.externalCustomer`; RFQ handoff actions above |
| Licensing | `plm.itemHeader.lic_*`, `plm.licensingStatus` / `plm.licensing_status`, `plm.licensing_feedback`, `plm.licensingMilestone`, `plm.LicenseFeedBacks`, `core.licenseList` (royalty rates) |
| Packaging | `core.packaging_type`; item carton / inner-pack columns on `plm.itemHeader`; Packaging Concept licensing statuses (packaging approval runs as its own workstream) |
| Samples | `dflow.sample`, `sample_event`, `sample_movement`, `sample_shipment`, `sample_box`, `sample_workflow`, `sample_factory_visit` |
| Factory approvals | `core.factory_approval`, `core.factory_approval_form`, `core.factory_approval_site` (program, approved, issued, expires) |
| Factories / vendors | `dflow.Factory`, `core.vendor`, `core.externalVendor` |
| Production / QC / shipment | `plm.ProdOrderHeader` (order no., customer PO, vendor, customer, ship / due / cancel dates and originals, factory-entered milestone dates, `inspection_result`, `qc_inspection_date`, `actual_etd`, `actual_Whse_eta`, container and booking refs, shipping-document flags, payment dates, cost), `plm.ProdOrderDetail` (per-line qty, WIP, cancelled qty, cost, dates), `plm.item_prod_order_detail_associations` (prepacks), `plm.prod_order_milestone_schedule`, sales-order link view `plm.v_prod_order_sales_order_link` |

## 4. Oracle's 12 journey stages against DesignFlow

Oracle reads today: `plm.designflow_item`, `plm.licensing_status` (including `milestone` rows; stale `plm."licensingMilestone"` snapshot access was revoked in `popcre/shared-db#7517`), `plm.licensing_feedback` (`apps/brain/brain/extract/designflow_journey.py`, `designflow_licensing.py`).

| # | Oracle stage | DesignFlow record that proves it | Read today? |
|---|---|---|---|
| 1 | Idea and concept | Mostly ClickUp (owner, 2026-12-13). DesignFlow: style review proposals, art pieces | No (ClickUp is read) |
| 2 | Design and artwork | Item creation, art pieces, licensing concept submission | Partly |
| 3 | Licensor concept approval | `licensing_status` Concept values, `lic_concept_*` | Yes |
| 4 | Customer pitch and selection | `item_customer_selling`; RFQ `sales_sent_to_sourcing` / `price_sent_to_sales` actions | No |
| 5 | Costing and quote | `RFQItem`, `RFQVendor` | Yes, live since the reader moved to `dflow_prod` (popcre/designflow-data-syncing#356) |
| 6 | Samples | `dflow.sample*`, `sample_movement`; production rows Sample Started / Photos | No |
| 7 | Licensor sample / pre-production approval | `licensing_status` Pre-Pro values, `lic_prepo_*`, `prepro_approval_date` | Partly (licensing history) |
| 8 | Packaging artwork | Packaging Concept licensing statuses; `packaging_type` | Partly (statuses in history, not separated) |
| 9 | Customer purchase order | ColdLion sales orders (Oracle's ERP reader); `ProdOrderHeader.customerPONo`, sales-order link view | ERP side only |
| 10 | Mass production | `ProdOrderHeader` milestone dates, `ProdOrderDetail` quantities | No |
| 11 | Quality check | `inspection_result`, `qc_inspection_date` (owner: QC is poorly recorded; DesignFlow is the only structured trace) | No |
| 12 | Shipment and handover | `actual_etd`, `actual_Whse_eta`, container refs. Customer receipt is **not** in DesignFlow; owner names ColdLion ERP | No; receipt stays blocked on the ERP source |

## 5. DesignFlow reads Oracle should add (plan order)

All are read-only grants to `oracle_directory_reader` in `popcre/shared-db`
(claim-first, one migration per item, like #7659), then an Oracle reader that
stores a dated stage summary per item in the pattern of
`designflow_journey.py`, cited per line or item, never as raw rows to users.
They all serve **B4** (its open blocker: "no feeds for idea / customer
selection / costing / packaging / QC; factory allocation order-level only")
and must land before C1 uses them.

1. **B4-DF1 Costing (stage 5).** Done: the reader uses the live `dflow_prod."RFQItem"` and `dflow_prod."RFQVendor"`. The `plm` copies stopped on 2026-07-10; do not read them.
2. **B4-DF2 Production, QC and shipment at line level (stages 10–12).** `plm."ProdOrderHeader"`, `plm."ProdOrderDetail"`, `plm.item_prod_order_detail_associations`, `plm.v_prod_order_sales_order_link`. Gives per-line factory, quantity and milestone dates (closes "factory allocation order-level only") and the only structured QC result. Done when a split-line pilot shows per-line factory and QC date, and a missing QC date stays a named gap.
3. **B4-DF3 Customer selection (stage 4).** `dflow.item_customer_selling`, `dflow.item_workflow_action`. Done when a pilot item shows which customer chose it and when pricing went to sales.
4. **B4-DF4 Samples (stage 6).** `dflow.sample`, `dflow.sample_event`, `dflow.sample_movement`. Done when a pilot item shows sample request and customer delivery dates.
5. **B4-DF5 Packaging split (stage 8).** Classify existing Packaging Concept statuses as their own stage (no new grant). Done by a stage-proof test that a packaging approval does not satisfy stage 3.
6. **C1-DF6 Factory approvals (context for advice).** `core.factory_approval*` — only when C1 needs approval expiry in recommendations.

Customer receipt (stage 12 completion) is outside DesignFlow; it stays blocked on the ColdLion receipt source the owner was asked about.
