---
summary: "Step 3.2 proof: concept-level authority rules and process-flow lifecycle states (048 second part), tests, deploy, live checks."
kind: proof
status: done
read-when: continuing plan_context_layer_and_messy_stream_brain.md Steps 3.3, 3.4 or 9.1, or adding a system-of-record rule
---

# Step 3.2 — authority rules and lifecycle states: verification

Issue #768, plan `plan_context_layer_and_messy_stream_brain.md` Step 3.2. Counts only.

## Shipped

- PR #803, merge commit `5f6ddc6342ff17f30409935a26fae6ae387b7b4d`, Brain CI run `46816305868` (green, includes web lint/typecheck), brain image run `46817304412` (green).
- Coolify `oracle-brain` deployment `jnxr3bjry8kmo3db16dwup8q` (drain → pin → deploy → health → undrain), 2026-12-02 12:43 AM EST.

## Tests (gate)

`apps/brain/tests/test_authority_rules.py`: `test_concept_authority_rule_boosts_designated_origin` (a concept rule ×5 multiplies the ClickUp edge score exactly 5× and leaves the email edge unchanged; designated-system passages are ordered first), `test_deprecated_flow_excluded_unless_history_question`, plus `test_effective_authority_multiplier_is_pure_and_bounded` and `test_authority_rule_crud_and_lifecycle_patch`. `tests/test_api_auth.py::test_authority_rule_routes_are_admin_only` (5 routes: 401 without token, 403 non-admin). `test_scoring.py`, `test_project.py`, `test_answer.py` green; `pnpm lint && pnpm typecheck` green.

## Production (live, 2026-12-02 12:44 AM EST)

- `GET /authority-rules` (admin) → `200 {"rules": []}`; invalid `POST` → `400`; `PATCH /flows/<unknown>/lifecycle` → `404`; same routes without admin → `401/403`.
- `cmap.authority_rule` exists with 0 rules; `cmap.process_flow.lifecycle_state`: 370 `active`.
- No rule was created in production: which source is authoritative for a function or concept is an owner decision, entered on `/map/functions` → "Systems of Record (Authority Rules)".

## Structural relations added (gap 12)

+0 by design: 3.2 re-weights existing evidence and filters flows; it creates no relations.

## For Steps 3.3–3.4

- `scoring.effective_authority_multiplier(tier, origin, role, rules)` = tier multiplier × strongest satisfied rule (no stacking). Origin/system match `cmap.source.origin`; role matches `source_role`.
- Projection applies rules per edge (function keys, entity types, normalised canonical names of both ends); answers apply function-scoped rules by ordering passages.

## Owner rule set entered (2026-12-02 12:50 PM EST)

Albert, 2026-12-02 12:30 PM EST: ERP (Coldlion) is authoritative for invoices, sales orders, purchase/production orders and shipments; DesignFlow PLM is authoritative for design and licensing "most of the time".

Entered through `POST /authority-rules` as an admin user (no SQL). `GET /authority-rules` → 9 rules:

| scope | key | authoritative origin | multiplier |
|---|---|---|---|
| concept | invoice, sales order, purchase order, production order, shipment | `order_history` (Coldlion ERP import) | 8.0 |
| function | finance-accounting, logistics-shipping | `order_history` | 8.0 |
| function | product-design-development, licensing | `designflow` | 3.0 |

- "Most of the time" has no soft-preference field. It is expressed as a lower boost (3× instead of 8×), so strong contrary evidence can still outrank it, and each rule is editable/deactivatable on `/map/functions`.
- Left without a rule (fit neither system): sourcing-vendor-management, sampling, production-quality, compliance-testing, it-systems, hr-administration, china-office-operations, sales-customer-accounts, executive-company-wide.

## Live conflict check

No conflict can show a preference yet: production has 0 sources with origin `order_history` (the ERP order import has not loaded rows yet) and 0 with origin `designflow` (no DesignFlow PLM document connector exists; current origins are email, teams_chat, clickup). The rules take effect automatically when those sources arrive. Re-check: a concept such as `sales order` with evidence from both `order_history` and `email`.

## Live conflict check, rerun (2026-12-09, 4:20 PM EST)

Read-only SQL on production. Counts only. Result: **no conflict can be won by a rule yet. The blocker has moved.** The cause is no longer "no sources". The rules cannot reach the sources that now exist.

- **Sources now exist.** Live (not retracted) sources by origin: `order_history` 797 (1,140 counting retracted revisions), `designflow_licensing` 3,035, `designflow_plm` 3. Every one is `rag_only` and `map_eligible = false`, with 0 embedded chunks, 0 mentions and 0 relations. All their chunks carry full-text search (797, 3,035 and 3).
- **Map and reports: unreachable.** Projection (`graph/project.py`) only reads relations from map-eligible sources. ERP and DesignFlow records have none, so the 9 rules cannot change any map edge.
- **Answers: limited reach.** The lexical arm can find these chunks. In `answer._fuse`, though, every `rag_only` hit ranks after every process (map-eligible) hit, before the authority score is used. A ×8 ERP rule therefore beats only other `rag_only` evidence (for example, rag-only email). It never beats a map-eligible email or ClickUp passage about the same sales order.
- **DesignFlow rules: correct.** (Corrected 2026-12-09, 4:45 PM EST. An earlier version of this section wrongly said these rules name origin `designflow`.) The 2 live DesignFlow rules (product-design-development and licensing, ×3) were updated on 2026-12-08 to origin `designflow_plm` and system `designflow_licensing`, so they do match the DesignFlow sources. The 9 rules are 6 ERP function and concept rules, 1 ERP logistics rule and 2 DesignFlow rules.
- Live rules: 9 active (unchanged).

Next step, tracked on #768 (PR #1170): rank rule-designated system-of-record records inside the process tier instead of after it. Re-check: a sales-order question whose evidence includes an `order_history` chunk and a map-eligible email chunk.

## Ranking fix and rule origins (2026-12-09)

- **Ranking:** `answer._fuse` now ranks a `rag_only` chunk inside the process tier when a matching active rule names its source as the system of record (`rule_matches_source`), so the rule's multiplier competes with process evidence. Undesignated `rag_only` chunks still rank after every process hit. Test: `test_rule_designated_operational_record_outranks_process_email`.
- **Gap found:** `designflow_licensing` chunks: 3,035, with 0 function tags, so any function-routed answer filters them out before ranking (fix: PR #1177). `order_history`: 1,003 of 1,140 chunks tagged at weight ≥ 0.3; `designflow_plm`: 6 of 6.

## Live conflict proof (2026-12-09, 5:41 PM EST) — passed

Same sales-order question (names one customer PO that appears in ERP and in email), asked live through `POST /answer` as an admin, before and after release `08e8346f` (#1170, #1177; also live in `cb47ce0c`). Routed function: sales-customer-accounts. Counts only, from `cmap.answer_trace` candidate order joined to source origin.

| | ERP `order_history` (rag_only) ranks | map-eligible email ranks | ERP chunks kept in context | ERP chunks cited |
|---|---|---|---|---|
| Before (4:52 PM EST, trace `6963e654`) | 29–38 (10 chunks) | 2–28 and later (29 chunks) | 0 | 0 |
| After (5:41 PM EST, trace `61e46c9d`) | 1–10 (10 chunks) | 12–38 (27 chunks) | 1 | 1 of 2 chunk citations |

The `sales order` concept rule (×8, origin `order_history`) now lifts the ERP records into the process tier, ahead of every map-eligible email chunk. Non-designated `rag_only` email still ranks last (39–52).

## Licensing tagging & scheduler verification (2026-12-10, 5:31 PM EST) — passed

- **Tagging backfill live:** `designflow_licensing_sync` job `55223cd5-4e1f-4835-a5c6-b3f5cc951682` finished `done` (`2:48 PM – 2:49 PM EST`); all `3,035 / 3,035` live `designflow_licensing` chunks and `3,035` sources carry `licensing` tags (`cmap.chunk_function` / `cmap.source_function`).
- **Scheduler decoupling live:** PR `#1280` (`889ddc1e`, `brain-main-scheduler` thread so main-lane sync checks run independently of `job is None` or held jobs) and PR `#1284` (`0aab5f09`, closes `#1281` by rechecking `is_draining()` between schedule steps) released to `oracle-brain` (`0aab5f09b59b26f316f834dd13cb2bc479c0f9ff`). Health `200`, workers resumed (`directory_sync`, `process_mining`, `intake_ingest` `done`).

