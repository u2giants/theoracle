---
issue: 768
status: OPEN
owner: claude session product-journey-23bb55 (edge-dev4), close-nested of the #768 answer-quality tree
---

# Close-nested: #768 answer-quality session tree (2026-12-10 5:40 PM EST)

## 0. Business decisions only the owner can make

None open. Already settled, do NOT re-ask: removing the four fictional test
documents (Albert said yes 2026-12-10 ~1:14 PM EST; done 1:17 PM EST).

## 1. What this application is

Oracle (https://github.com/u2giants/theoracle) is POP Creations' internal
company brain: it reads company email, Teams, ClickUp, meetings and documents
into Supabase Postgres and answers staff questions with citations. The Python
"brain" service runs on Coolify at https://oracle-brain.designflow.app; jobs
run from the `cmap.job` queue inside it.

## 2. What this tree set out to do

Make live answers pass an independent quality check (#768: Codex passes 7 of 8
with at least 0.90 support), and repair the report builds answers depend on.

## 3. Tree closed

- This session ("Theoracle #768 answer quality handoff", product-journey-23bb55):
  done; its docs branches merged; no worktree work left.
- [Oracle #1165: repair failing report builds](#local_d93a7a62-5913-49e8-8bde-2e8a8772b4ce):
  done. Issue #1165 closed.
- [Oracle #1251: stop runaway spreadsheet reads](#local_19263862-2ff0-4e7e-9f06-6701b901ae2e):
  done, no code needed (already fixed by a same-day table-chunking fix). Issue #1251 closed.
- Round-3 answer fixes: running in Albert's own Codex chat (not a linked
  session; state unverified from here).

## 4. Landed (verified merged)

https://github.com/u2giants/theoracle/pull/1160, /1164, /1173, /1185, /1187
(answer fixes), /1186 and /1247 (plan status, drift, round-2 handoff),
/1242 (report builds survive the 2-minute statement limit; live in image
`5f19eb79`, report build finished 2:36 PM EST: graph version 103 has 13
function reports and 1 company report, provisional until 3,623 deferred
small-area reports are written by follow-up runs the build queues itself).
Four fixture sources deleted 1:17 PM EST
(https://github.com/u2giants/theoracle/issues/768#issuecomment-7595962182).

## 5. What did NOT work

See section 4 of the round-2 handoff:
https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T1746Z-edge-dev4-claude-768-answer-quality-round2.md
Added since: releasing during another session's long job restarts it (the
report build restarted at 1:29 PM EST and recovered on its own); a first
deletion attempt returned 503 during a restart and succeeded on retry.

## 6. Open tasks

### Task 1 — Round-3 answer fixes and live recheck (#768)
- State: Albert opened a Codex chat with this brief at about 1:14 PM EST;
  progress not verified from here. Step 1 of its handoff (fixture removal) is
  already done.
- Next action: before starting anything, check #768 comments and open PRs for
  the Codex chat's work; continue only what it has not done. Follow section 6
  steps 2–8 of the round-2 handoff (URL above).
- Done when: Codex passes at least 7 of 8 with mean verified support at least
  0.90, numbers on #768, plan STATUS updated, round-2 handoff deleted.
- Issue: https://github.com/u2giants/theoracle/issues/768. Resume: fresh from main.
- Blockers: none; never run in parallel with the Codex chat on the same files.

### Task 2 — Recommendation refreshes stuck in the queue (#768)
- State (checked 5:35 PM EST): still valid and now THREE, not two: `recommend`
  jobs `e40002f2` (queued 2:36 PM EST), `8e1bc6fa` (3:47 PM EST), `f340ee2f`
  (5:04 PM EST), all `main` lane, empty payload, 0 attempts. Ahead of them in
  the same lane: 1,992 queued `decisions`, 11 queued + 13 running
  `read_source`, 1 running `communities` follow-up.
- Next action: read how the worker orders `main`-lane jobs and whether
  `recommend` is starved by `decisions`; if starved, give `recommend` a
  priority or lane fix (PR, release through the #768 slot), and collapse
  duplicate empty-payload refreshes into one.
- Done when: one `recommend` job reaches `done` and the recommendations read
  the 2:36 PM EST reports; queued duplicates do not pile up again.
- Issue: open one ("recommendation refresh starved behind backlog") and link
  #768. Resume: fresh from main.

## 7. Constraints

As in section 7 of the round-2 handoff: numbers only on GitHub (public repo),
one release at a time through the #768 slot, always undrain, Supabase pooler
cap 15 clients (brain holds 13), EST times read from vps2.

## 8. Access

vps2 (`op`, `psql`, Docker); 1Password vault `vibe_coding` (references in the
round-2 handoff section 8). Private evidence on vps2 in
`~/oracle-answer-quality-2026-12-09/`.

## 9. Risks

- The Codex chat and a new session may duplicate round-3 work: check first.
- Reports are provisional until follow-up `communities` runs finish.

## Child handoffs

None written by the children (both finished). Predecessor still open:
https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T1746Z-edge-dev4-claude-768-answer-quality-round2.md
