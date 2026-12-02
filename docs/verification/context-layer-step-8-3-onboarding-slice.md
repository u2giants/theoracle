---
summary: "Step 8.3 proof: zero-wiki onboarding slice API and the 'Your Company Map Starting Point' card on /map/ask; tests, screenshot, deploy."
kind: proof
status: done
read-when: continuing plan_context_layer_and_messy_stream_brain.md after Step 8.3, or changing the onboarding slice or the /map/ask starting-point card
---

# Step 8.3 — onboarding slice: verification

Issue #768, plan Step 8.3. Synthetic fixtures only.

## Shipped

- `apps/brain/brain/api/onboarding.py`: `GET /onboarding/slice/me` (any signed-in employee, own slice only) and `GET /onboarding/slice/{employee_id}` (admin only). Read-only. Builds the slice from existing tables:
  - role: the employee's Person entity (unique name match only, never a guess) and `cmap.person_role_map`;
  - function: the employee's department mapped through the function vocabulary;
  - recent threads: kept message threads the employee wrote in (matched by email), non-retracted sources only;
  - accounts: Customer / Licensor / Vendor entities mentioned in those threads;
  - flows, function report summary, active decisions (non-retracted), open questions, and a count of open disagreements;
  - `playbook_available`: true only if the optional `#520` role-playbook table exists and has rows.
- Three starter prompts by fixed rules, no model call: one summary question (top account, else top flow, else the area), one gap question (top open question, else the area), and one correction check (top decision, else the role).
- `apps/web/app/map/_components/onboarding-card.tsx`: the dismissible "Your Company Map Starting Point" card on `/map/ask`. It loads after the page, so the question box never waits for it. Clicking a prompt fills the question box.

## Tests (gate)

`apps/brain/tests/test_onboarding_slice.py::test_slice_preloads_accounts_and_three_starter_flows`, `::test_slice_without_any_data_still_gives_three_prompts`, `::test_slice_routes_respect_auth`; `tests/test_api_auth.py` green. `pnpm lint && pnpm typecheck` clean. Playwright `tests/map.spec.ts` "ask page shows the onboarding starting point with three starter prompts" passed locally; screenshot `apps/web/tests/__screenshots__/map/28-onboarding-card.png`.

## Production (2026-12-02 2:23 AM EST)

- Live in brain version `64ef4215` (Coolify deployment `j6fwhtmdyrhaaqjjmcgceduo`, which also carries Step 8.1). Health ok; background work resumed at 2:23 AM EST.
- `GET /onboarding/slice/me` as a regular employee: role and function found, 5 recent threads, 5 accounts, 5 flows, 0 decisions, 3 open questions, and the 3 starter prompts (summary, gap, correction).
- `GET /onboarding/slice/{another employee}` as a regular employee: 403.
- Speed: the slice took 7.6 s. The card loads after the page, so the question box is not delayed, but the card appears late. The likely cause is matching message authors by email across about 42,000 messages without an index. Follow-up: add an index on lower(author_ref) or keep a per-employee thread list.
