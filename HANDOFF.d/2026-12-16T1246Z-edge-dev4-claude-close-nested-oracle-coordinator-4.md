# Close-nested — Oracle evidence refactor coordinator 4 (#768)

Owner on write: Claude, Oracle coordinator 4, edge-dev4.
Issue: https://github.com/u2giants/theoracle/issues/768
Written: 7:46 AM EST Dec 16, 2026.

## 1. Goal

Hand the #768 coordinator role to a fresh coordinator that does no task work
itself. It starts one nested session per open task below.

## 2. Tree closed

| Session | Final state | Branch |
|---|---|---|
| Oracle coordinator 3 (parent) | closed | landed |
| Oracle release owner (oracle-release-2) | wrapped up, renamed `closed.`; handover note in the private shared notes folder `release-owner-2-handover.md` | landed |
| Oracle B1 successor | closed; B1 done (#1794) | landed |
| Oracle: ScaleDown settings from POP Admin | closed; ScaleDown already gone (#1806) | landed (#1808) |
| Oracle C3 successor | asked to wrap up at 7:45 AM EST Dec 16; its handoff is landed (#1820) | landed |
| Teams-links, C1, medium-refresh, impersonate | closed earlier | landed |

## 3. Landed (verified merged on GitHub)

- https://github.com/u2giants/theoracle/pull/1794 — B1 closed with evidence.
- https://github.com/u2giants/theoracle/pull/1792 — intake lock released every 5 s during mail copy writes.
- https://github.com/u2giants/theoracle/pull/1807 — `auth_expired` re-probes every 30 min. This fixed the
  Dec 15 email stop at 7:01 AM EST: one 401 had parked email for good. Live 9569faa5 at 1:52 PM EST Dec 15.
- https://github.com/u2giants/theoracle/pull/1809 — failed history reads record why.
- https://github.com/u2giants/theoracle/pull/1810 — the email delta skips a mailbox during its history re-read.
  Live efc16d68 at 7:59 PM EST Dec 15.
- https://github.com/u2giants/theoracle/pull/1808, https://github.com/u2giants/theoracle/pull/1820 — handoffs.
- Resolve (linking) job backlog drained: 4 runs 5:29–8:54 PM EST Dec 14. The last run ended without
  hitting the 3000-call cap. The chain now continues on its own.
- Live brain efc16d68, `/health` ok at 7:45 AM EST Dec 16.

## 4. Open tasks (dependency order)

### Task 1 — Oracle release owner 3 (start first)
- Goal: one session owns every Oracle Brain deploy (Coolify `oracle-brain`), with drains, hourly
  normal slots and immediate outage releases.
- State: no release owner since 7:44 AM EST Dec 16. Nothing is queued to ship.
- Next action: read `release-owner-2-handover.md` in the coordinator's private shared notes folder,
  then support the C3 rollback rehearsal.
- Done-when: never on its own; wrap up when the coordinator says.
- Rule: deploys restart the resolve job chain. That's expected and it resumes.

### Task 2 — C3 finish (after: Task 1 for the rehearsal)
- Brief = https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-16T1245Z-edge-dev4-claude-c3-history-rereads.md
- Remaining: 3 history re-reads (b5e2b393, d2fa2454, da677d4b) run one at a time; A1 recapture
  (`missing_before_window` ≈ 0); health panel; rollback rehearsal with the release owner; two clean
  cycles; mark the C3 row ✅ on #768.
- Resume: fresh from main.

### Task 3 — D1, D2, E1 of the #768 plan (after: Task 2)
- Goal: run the next plan steps exactly as the plan defines them. Read the plan's STATUS first
  (plan file named in https://github.com/u2giants/theoracle/blob/main/AGENTS.md documentation map, #768 body).
- Next action: the coordinator reads the #768 plan rows D1, D2 and E1 and starts one session per row.
- Done-when: each row ✅ with live evidence on #768.

### Task 4 — Delete four blank Coolify env entries (blocked)
- Issue: https://github.com/u2giants/theoracle/issues/1806 (closed; the cleanup is still pending).
- The entries are `SCALEDOWN_API_KEY` and `BRAIN_SUBQ_API_KEY` on `oracle-brain`, each in both the
  production and preview environments. All are empty and harmless.
- Blocked: both saved Coolify tokens get 403. This needs a Coolify API token with write/root scope
  for the team owning `oracle-brain`, saved in 1Password `vibe_coding`. No one owns obtaining it.
  Never ask Albert to create it.
- Done-when: the four entries are gone and Brain `/health` is ok after a redeploy.

### Task 5 — Open review-finding issues tagged #768 (advisory)
- 15 open review-finding issues reference #768, for example #1724, #983, #1675, #1545, #1518, #1453,
  #1620, #1592, #1103, #1661, #1637, #1598, #1524, #1502 and #1437.
  List: `gh issue list --search "Review finding 768 state:open"`.
- An automatic fixer handles them. Following the smallest-fix rule, fix only Blocking ones; Notes go to
  follow-ups. Never gate the plan on them.

## 5. Child handoffs

- https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-16T1245Z-edge-dev4-claude-c3-history-rereads.md
- https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-15T1844Z-edge-dev4-claude-scaledown-coolify-cleanup.md
- https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-14T1600Z-edge-dev4-claude-oracle-c3-recovery.md
  (superseded by the Dec 16 C3 file; delete it when C3 closes)

## 6. Tried and failed

- The Exchange ApplicationAccessPolicy revocation test (Dec 14) was never enforced by Graph after 85 min.
  It's recorded as unproven on #768, and the test policy and group were removed. Don't retry it as a live control.
- Coolify log reads with the observer token get 403; use the `cmap.job` error column instead.

## 7. Rules

Times in EST. Secrets only in 1Password `vibe_coding`. Never scan on the session pooler (5432); use 6543 or MCP.
Never merge on red. Releases only through the release owner. Rename each finished child session with a
`closed.` prefix (Albert's standing request).

## 8. Retention

Delete this file when Tasks 1–3 are done, or when a later coordinator handoff supersedes it.
