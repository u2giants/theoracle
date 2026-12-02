---
summary: "Step 6.2 proof: constitution/glossary API, /map/constitution page and advisor role lenses on /answer; tests, screenshots, deploy."
kind: proof
status: done
read-when: continuing plan_context_layer_and_messy_stream_brain.md Steps 7.1, 8.1 or 8.3, or changing the constitution page, glossary review or answer lenses
---

# Step 6.2 — constitution/glossary API, page and advisor lenses: verification

Issue #768, plan Step 6.2. Synthetic fixtures only.

## Shipped

- `apps/brain/brain/api/constitution.py`: `GET /constitution` and `GET /glossary` (any signed-in employee); `PUT /constitution` (admin; 1,000-token cap; writes `version+1` and flips active in one transaction); `POST /glossary`, `PUT /glossary/{id}` (admin; edit, promote to `canonical`, or `deprecated`); `POST /constitution/count` (live token counter).
- `apps/brain/brain/answer/lenses.py`: six code-owned lenses (`coo`, `licensing`, `pm`, `sourcing_china`, `finance`, `sales`). Each adds a fixed 3-bullet focus checklist marked "never cite", and nudges routing toward its functions only when routing is unsure. A confident route is never changed.
- `POST /answer` takes an optional `lens`. With no lens the call path, prompt and reply are unchanged. With a lens the reply adds `lens` and `lens_trace` (`prior_applied`, `prior_function`).
- Web: `/map/constitution` (view/edit, token counter, approve/retire suggested terms), linked from the map home; "View as" picker on `/map/ask`.

## Tests (gate)

`apps/brain/tests/test_constitution.py::test_lens_none_preserves_routing`, `::test_lens_applies_prior_and_records_in_trace`, `::test_lens_rejects_unknown_and_injected_values`, `::test_constitution_writes_are_admin_only`, `::test_constitution_and_glossary_api_round_trip`; `tests/test_api_auth.py`, `tests/test_answer.py` green. `pnpm lint && pnpm typecheck` clean. Playwright `tests/map.spec.ts` "constitution page shows draft, token counter and glossary review" passed locally; screenshots `apps/web/tests/__screenshots__/map/25-constitution-page.png`, `26-glossary-approved.png`, `27-ask-lens.png`.

## Production (2026-12-02 1:34 AM EST, version `b85fd3a8`)

As a regular (non-admin) employee: `GET /constitution` 200 with 6 lenses (no summary yet, see Step 6.1 proof); `GET /glossary` 200; `PUT /constitution` 403; `POST /answer` with an unknown lens 400.
