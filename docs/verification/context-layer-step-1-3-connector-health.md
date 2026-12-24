---
summary: "Step 1.3 proof: connector health, roster API and Sources-page panel live in production; review findings #786/#795 fixed; intake lanes."
kind: proof
status: done
read-when: continuing plan_context_layer_and_messy_stream_brain.md Phase 1 or checking connector health
---
# Step 1.3 — connector health and roster on the Sources page: verification

Issue #768. No staff names or emails here; the live screenshot shows the connector strip only.

## Shipped
- PR #802, merge `b85fd3a8a4055fdb68258d5c81d28f343ffcac24`, Brain CI run `46816440027` (green), brain image run `46824000679` (green); Playwright company-map browser test green.
- Coolify `oracle-brain` deployment `dd5l6651dccecbpbc6cqwmie`, released through drain, live 2026-12-02 1:35 AM EST (also carries Steps 6.1/6.2).

## Tests (gate)
`tests/test_sources_health.py` (connectors with lag), `tests/test_intake_api.py` (roster PUT validation + backfill queueing, pause/resume clears backoff), `tests/test_api_auth.py` (4 new admin-only routes), web lint + typecheck clean, Playwright `map.spec.ts` seeded `auth_expired` connector with screenshot `apps/web/tests/__screenshots__/map/23-health-connectors.png`.

## Also in #802
- All 5 findings of #795 fixed with regression tests (later-message retraction re-assembles earlier siblings; hard-deleted refs dropped; source-less flows forgotten; no backfill queueing for blocked origins; backoff exponent clamped).
- #786: 046 schema test now asserts no roster seeding and `suppress_recollect NOT NULL DEFAULT false`; roster origins validated at the API.
- Delta and backfill `intake_collect` run on their own worker lanes (`intake`, `intake_backfill`), so a 90-day backfill no longer delays the 30-minute delta or rebuilds.

## Live, 2026-12-02 1:37 AM EST
`https://oracle.designflow.app/map/sources` (admin): "Stream connectors" shows ClickUp, Email, Teams chat — all healthy, 0 min behind, last success 1:34 AM EST, each with Pause. "Monitored staff roster" expands to the 4 roster members, all active, histories loaded. Production jobs: delta `intake_collect` ran on lane `intake`.

![live connectors](assets/context-layer-step-1-3-live-connectors.jpg)

Follow-up: [causes and fix of the failed email and Teams reads](2026-12-02-768-failed-email-teams-reads.md), measured 2026-12-02.
