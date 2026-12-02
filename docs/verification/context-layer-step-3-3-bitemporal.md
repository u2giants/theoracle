---
summary: "Step 3.3 proof: deterministic bi-temporal relation expiry, relation cardinality audit, default-off prior-context gate; tests, deploy, live checks."
kind: proof
status: done
read-when: continuing plan_context_layer_and_messy_stream_brain.md Steps 3.4, 8.1 or 9.1, marking a relation type exclusive, or considering BRAIN_RELATIONS_PRIOR_CONTEXT_ENABLED
---

# Step 3.3 — bi-temporal expiration & gated prior context: verification

Issue #768, plan `plan_context_layer_and_messy_stream_brain.md` Step 3.3. Counts only.

## Shipped

- PR #815, merge commit `e1c8f4bcad80db7843d6b6cd07fd9cc57f0aea91`, Brain CI run `46820260073` (green), brain image run `46821402632` (green).
- Coolify `oracle-brain` deployment `gtetg8ncnagzkjj17rxakk1j` (drain → pin → deploy → health → undrain), 2026-12-02 1:02 AM EST.

## Pre-coding cardinality audit (production, 2026-12-02 12:40 AM EST)

Subjects with more than one current target, per rel_type: APPLIES_TO 7,986 / 34,730; HANDS_OFF_TO 143 / 857; PART_OF 66 / 572; USES 99 / 482; PRECEDES 77 / 459; BLOCKED_BY 54 / 346; DEPENDS_ON 71 / 313; PERFORMS 97 / 201; PRODUCES 61 / 195; CAUSES 14 / 148; MENTIONS 47 / 124; EXCEPT_WHEN 12 / 86; OWNS 17 / 53; CONTRADICTS 4 / 31. No single-owner or reporting predicate (`reports_to`, `managed_by`, …) exists in the extraction vocabulary, so all 14 types are seeded `non_exclusive` in `cmap.relation_cardinality`. Marking a type `exclusive_per_subject` (admin, one SQL row) turns expiry on for it at the next resolve/project.

## Tests (gate)

`apps/brain/tests/test_bitemporal_extraction.py`: `test_exclusive_replacement_vs_corroboration_and_retraction_restore`, `test_overlapping_dates_create_contradiction_not_silent_expiry`, `test_028_replay_preserves_independent_retracted_at`, `test_prior_context_disabled_by_default_and_never_breaks_quotes`. `test_prompts.py`, `test_relations.py`, `test_resolve.py`, `test_project.py` green; full brain suite 931 passed locally, green in CI.

## Production

Measured read-only 2026-12-02 1:33 AM EST after the first `project` job on the new image (job finished 1:31 AM EST; graph version 64, 51,177 nodes, 53,484 edges):

- Schema: 5 new `cmap.relation` columns present; `cmap.relation_cardinality` has 14 rows, all `non_exclusive`.
- Retraction sync: 135 of 135 relations whose source is retracted now carry `retracted_at` (before: 0) and leave projection.
- `valid_from` populated for 85,484 of 85,484 relations from `source.effective_date`.
- Expired edges: 0, as expected while no predicate is exclusive (expiry and restore are proven on fixtures).
- `BRAIN_RELATIONS_PRIOR_CONTEXT_ENABLED` unset in production (default `false`).

## Structural relations added (gap 12)

+0 by design: 3.3 expires or restores existing edges; it creates none.

## For Step 3.4 and later

- Current-state reads must filter `valid_to IS NULL AND retracted_at IS NULL` (projection and answer quotes do). `retracted_at` follows `cmap.source.retracted_at` and is independent of `status`.
- Expiry is recomputed from scratch on every resolve, project and retraction (`brain.resolve.bitemporal.expire_exclusive_relations`).
- `BRAIN_RELATIONS_PRIOR_CONTEXT_ENABLED` stays `false` in production until the offline #607 precision audit compares ordinary vs batched `relations_messages` output with the block on and off.
