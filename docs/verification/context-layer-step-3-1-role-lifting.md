---
summary: "Step 3.1 proof: automatic Person-to-Role lifting (048 first part), tests, deploy, and what it added in production (counts only)."
kind: proof
status: done
read-when: continuing plan_context_layer_and_messy_stream_brain.md Steps 3.2, 3.3, 3.4, 4.1, 8.1 or 9.1, or checking what role lifting added
---

# Step 3.1 — automatic Person-to-Role lifting: verification

Issue #768, plan `plan_context_layer_and_messy_stream_brain.md` Step 3.1. Counts only; no names or source text.

## Shipped

- PR #796, merge commit `86d8d125d3e785d3db3769f656b706c1997a2602`, Brain CI run `46808167443` (green), brain image run `46809398327` (green).
- Follow-up PR #798 (merge `4f54a486ee9bac9b9714b2eaccd959f3ee7dedc2`, Brain CI `46812065084`, image `46813166059`): lifting also runs after each directory sync, because production `resolve` currently fails before reaching it (OpenRouter guardrail excludes the embedding model, 404 `model-ignored-by-guardrail`).
- Coolify `oracle-brain` deployments `h05ubvw66cljauoeeregejpw` (86d8d125, 11:42 PM EST) and `jru99fndifugczeswusnhvl0` (4f54a486, 11:55 PM EST), both finished; `/health` ok; migration 048 present (`cmap.person_role_map`, `cmap.accountable_role_v`, both `flow_step` columns).

## Tests (gate)

`apps/brain/tests/test_role_lifting.py`: `test_person_lifted_to_directory_role_in_flow_step`, `test_two_people_same_role_merge_onto_one_role_step`, `test_ambiguous_first_name_not_misassigned`, `test_gap_target_uses_evidence_contributor_not_mention_count`, `test_accountable_role_view_is_deterministic`, `test_role_change_records_previous_role`, plus `test_extracted_role_only_when_consistent`. `tests/test_flows.py`, `tests/test_resolve.py`, `tests/test_contradictions.py`, `tests/test_schema.py` green (64 passed locally; full brain suite green in CI). Synthetic people only.

## Production

Measured read-only 2026-12-01 11:59 PM EST, after the first directory sync on the new image:

- `cmap.person_role_map`: 54 people mapped onto 20 distinct roles (49 `directory`, 5 `extracted`, 0 `admin`). Before: table did not exist.
- `cmap.flow_step`: 1,529 of 7,017 steps now carry `performer_role_entity_id` (all from existing Role performers; no stored step had a Person performer yet, so `observed_person_entity_ids` is 0 until `process_pass` re-runs with Person in its inventory).
- `cmap.accountable_role_v`: an accountable role for 11 functions.

## Structural relations added (gap 12)

Role lifting writes `cmap.person_role_map` rows and flow-step role links, not `cmap.relation` rows, so the Step 3.4 query shows **+0** PERFORMS / HANDS_OFF_TO / PRECEDES / DEPENDS_ON / PART_OF (production before and after: PERFORMS 1,199; HANDS_OFF_TO 1,570; PRECEDES 820; DEPENDS_ON 532; PART_OF 804). That is by design: the step's "who does what" contribution is the person→role map and role-level flow steps counted above, which Step 3.4's baseline should count alongside relations. Fixture: 1 person→role, 1 role-level step merged from 2 people.

## For Steps 3.2–3.4

- `048_role_lifting_and_authority_rules.sql` is re-applied on every brain start; 3.2 and 3.3 append their DDL below the Step 3.1 section and add their tables to `EXPECTED_TABLES`.
- `cmap.accountable_role_v` covers flow steps only; Step 4.1 (`049`) must `CREATE OR REPLACE` it adding `decision_record.decider_role_entity_id`.
- Lifting runs inside `run_resolve` (under the entity-write lock); admin overrides are rows with `origin='admin'` and are never touched.
- Lifting also runs in every `directory_sync` (a priority job, #1126). A long resolve run hands the entity-write lock to a queued waiter every 30 s (#1135), and only the linker worker runs resolve (#1133), so the sync is not starved. Live: the sync waited 37 s and lifted a former Design Project Manager on 2026-12-09.
- `gap_target` now returns `(department, employee name or None, employee_id or None)`.
- After any role change, re-run the ClickUp actors-only refresh only once the brain's ClickUp catalog is fresh (30 minutes after the change, or after a restart); an earlier refresh reuses the old roles. A title correction (not a real job change) must also clear `role_changed_at` and `previous_role_entity_id`, or every step before the correction loses its role (2026-12-09).

## Entity merge regression

The [December 9 merge proof](https://github.com/u2giants/theoracle/issues/768#issuecomment-7566414360)
used a manual copy to preserve 12 function assignments and one decision
reference before merging the duplicate. [#1189](https://github.com/u2giants/theoracle/pull/1189)
now repoints references in the normal merge and has a passing integration
test. Use `directory`, `extracted`, or `admin` for role-map fixture origins.
For the next owner-approved real merge, verify the kept entity's function
assignments against the distinct union of the two pre-merge sets.
