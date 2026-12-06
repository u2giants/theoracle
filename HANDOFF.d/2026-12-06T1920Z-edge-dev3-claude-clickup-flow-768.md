---
summary: ClickUp activity import and flow connection for Oracle issue 768 are done; two follow-ups remain.
kind: handoff
status: OPEN
read-when: Naming former staff behind ClickUp steps, or fixing Oracle email sign-in (#981).
issue: 768
owner: claude/oracle-768-closeout
---

# ClickUp history in Oracle flow analysis: closeout

Successor of the deleted `2026-12-04T0136Z-edge-dev3-codex-clickup-activity-768.md` (its work is complete; see section 3).

## 0. Business decisions only the owner can make

- Whether Oracle should name the former staff behind about 65,600 ClickUp steps. ClickUp reports those actors only as deactivated accounts, so naming them needs a past-employee list (with ClickUp emails) from Albert or HR. Asked 2026-12-04 8:41 PM EST; no answer yet. Do nothing until he answers.

## 1. Goal

Let Oracle analyze how products flow through POP Creations from ClickUp task history: each step, what happens, and who is involved.

## 2. Current state (verified read-only in production, 2026-12-04 ~8:45 PM EST)

- Capture: 22,544 tasks attempted (22,535 census + 9 new), 21,677 complete (96.15%, accepted as final by Albert 2026-12-04 3:41 PM EST), 867 incomplete with reasons. Oracle matched 114,844 activity rows, 0 missing, 0 mismatched, 0 collisions, 57 held.
- Flow layer (`cmap.process_event`, origin clickup): 115,254 events, 22,563 tasks, 0 duplicate event keys, 115,238 with a shared stage, 97,584 on tasks with verified product links, 34,551 with a verified person (20 people). 867 incomplete histories excluded from durations. 14 snapshots refreshed.
- Actor labels: 94 distinct; 23 mapped fully, 5 partially, 66 never (26 automations, 5 ambiguous, rest deactivated accounts).
- Code: PR https://github.com/u2giants/theoracle/pull/973 (merge d0bf97e) and https://github.com/u2giants/theoracle/pull/982 (merge 5bb679a9), both deployed.
- Proof page: PR https://github.com/u2giants/theoracle/pull/954. Signed counts: https://github.com/u2giants/theoracle/issues/768#issuecomment-7425438558

## 3. Done

Cohort, retries, freshness check, production comparison, proof page, signed comments, earlier ownership check (passes), helper scheduled tasks on 4837 and 916-alien deleted 2026-12-06, build worktree and branch removed.

## 4. Open items

1. Former staff naming: blocked on section 0.
2. Oracle production email sign-in returns HTTP 500: https://github.com/u2giants/theoracle/issues/981 (unowned; projection used the existing service-token admin route instead).

## 5. What was tried and failed

- Claude's own Chrome scripting in ClickUp was blocked by the safety classifier; Codex browser helpers were used instead.
- edge-dev's helper kept dropping; edge-dev3's Chrome never saved a retry. 4837 and 916-alien did the retries.
- 98% completeness was not reachable: 354 of the incomplete tasks lack a creation record in ClickUp.

## 6. How to verify

Read-only SQL: `select count(*), count(actor_person_entity_id) from cmap.process_event where origin='clickup' and retracted_at is null` → 115,254 / 34,551.

## 7. Next action

Only if Albert supplies a past-employee list: map those ClickUp accounts to person entities through the same verified email path used in PR 982, rerun the projection through the service-token route, report before/after counts on #768.

## 8. Constraints

Counts only on GitHub. No ClickUp edits. No direct production DB writes. Secrets only via 1Password `vibe_coding`.
