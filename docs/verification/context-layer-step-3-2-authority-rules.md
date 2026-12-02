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
