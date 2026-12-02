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
