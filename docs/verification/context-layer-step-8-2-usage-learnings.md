---
summary: "Step 8.2 proof: usage-learning tie-breakers (052 second part), shipped off, boost capped at 0.15, never crosses authority tiers; tests and production state."
kind: proof
status: done
read-when: turning on BRAIN_USAGE_LEARNING_ENABLED, reviewing learnings at /learnings, or changing retrieval ranking
---

# Step 8.2 — usage-learning tie-breakers: verification

Issue #768, plan `plan_context_layer_and_messy_stream_brain.md` Step 8.2. Counts only; no names or source text.

## Shipped

- `cmap.usage_learning`, appended below the Step 8.1 section of `052_proactive_and_usage_learnings.sql`, exactly as the plan lists, plus `source_ids` (so a learning backed only by retracted sources can be superseded). The cap check is written `boost <= 0.15::real` because a `real` 0.15 is slightly above the numeric 0.15 and the cap itself would otherwise be refused.
- `BRAIN_USAGE_LEARNING_ENABLED` (default `false`) in config, Coolify compose and `docs/configuration.md`. While off, `curate_learnings()` returns nothing, no job is queued and answers are unchanged.
- `apps/brain/brain/learnings.py`:
  - `apply_learning_tiebreaker()` runs after RRF fusion in `_select_chunks`. A matched active learning adds at most +0.15 to a passage's score, normalized within its group. Passages only move within their group (authority tier, operational `rag_only`, superseded), so a boosted `standard` passage never passes an `authoritative` one. It only reorders passages retrieval already found, so the similarity floor, lexical match, lifecycle and function scope still decide what gets in. Any error leaves the order unchanged.
  - `curate_learnings()` (worker job `curate_learnings`, queued weekly while on) mines applied correction notes and the latest eval run's dropped expected sources, matched against canonical glossary terms. It reads the #520 feedback table only when `to_regclass` finds it. It supersedes learnings backed only by retracted sources and the weaker side of a term pointing at several departments. A rejected learning is never revived.
- `GET /learnings` and `PATCH /learnings/{id}` (`status='rejected'`), admin only.

## Tests

`tests/test_usage_learnings.py::test_learning_is_tiebreaker_not_veto`, `::test_curate_prunes_contradictory_and_retracted_learnings`, `::test_rejected_learning_never_boosts`, `::test_learning_disabled_by_default`; `tests/test_api_auth.py` (new routes admin-only); `tests/test_schema.py` (`usage_learning` in `EXPECTED_TABLES`); full `uv run ruff check . && uv run pytest` green.

## Production

See the #768 comment for this step: the PR, merge SHA, CI run and live state. The switch stays off; turning it on is a later decision.
