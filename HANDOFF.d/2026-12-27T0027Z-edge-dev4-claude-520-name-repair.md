---
summary: "The repair of double names and misplaced first names (#520, row G3) is built and merged. The first live group has not run. This file says how to run it safely, and lists the other open rows of the repair program."
kind: handoff
status: OPEN
read-when: "Continuing row G3 of the repair program, or any other open row of issue 520."
issue: 520
owner: claude/520-close-handoff
---

# Repair program: finish the name repair (G3) and the rows that wait (#520)

Written December 26, 2026, 7:28 PM EST, on edge-dev4. The session was closed on Albert's order while this work was still open.

## 0. Business decisions only the owner can make

Nothing here blocks G3. Look at [Questions for Albert](https://claude.ai/artifact/HPPhzjVmFJRi5qUxeakGkW) first: an item may already be asked there.

- **E3, missing kinds of relationships (blocks only E3).** Reading documents again for them costs money. Recommendation: the process documents only, about $25, before the full run of about $1,800 to $3,600. Both figures are estimates.
- **H5, daily spending limit (blocks only H5).** One figure is needed, after one to two weeks of recorded cost. Recommendation: wait for the record, so not before January.

**Already settled, do not ask again:**
- December 24, 2026 (Q115): private talk is filtered out of calls first. Oracle may then use the rest in answers to anyone, but nobody can open or read a transcript.
- November 16, 2026: no weekly briefing yet (I4).
- Interviews and Teams replies to staff stay off until Albert reviews (F5, H3).

## 1. What this application is

Oracle is the private Company Map of POP Creations, a licensed home-decor company. It reads email, Teams, ClickUp, meetings and order systems, and answers staff questions with quoted evidence. The repository is public.

- **Web:** [apps/web](https://github.com/u2giants/theoracle/tree/main/apps/web), Next.js on Vercel, https://oracle.designflow.app. A merge deploys it.
- **Brain:** [apps/brain](https://github.com/u2giants/theoracle/tree/main/apps/brain), Python, on Coolify as `oracle-brain` ([health](https://oracle-brain.designflow.app/health)). A merge builds an image. Putting it live is a separate release by the **release owner**: the chat "Company brain architecture review", or its successor. Find out who that is before asking.
- **Database:** Supabase Postgres, schema `cmap`. An *entity* is one entry on the map (a person, customer or process). A *mention* is one place in a document that names it.
- **Program plan:** [plan_oracle_repair_and_consultant_upgrade.md](https://github.com/u2giants/theoracle/blob/main/plan_oracle_repair_and_consultant_upgrade.md). Read its STATUS first. Do not re-plan.

## 2. What we set out to do, and why

Carry the repair program forward. The last large piece is G3. One person can stand on the map as two entries, and a bare first name in a document can be linked to the wrong person with that name. Both make answers about people wrong or thin. G3 counts these cases and repairs them, with an undo.

## 3. Current state

| Change | What | State |
| --- | --- | --- |
| [#2689](https://github.com/u2giants/theoracle/pull/2689) | The count, which changes nothing | live |
| [#2746](https://github.com/u2giants/theoracle/pull/2746) | Steps join, move and undo; table `cmap.entity_repair` (setup file 164) | live since December 26, 12:56 AM EST |
| [#2756](https://github.com/u2giants/theoracle/pull/2756) | Automatic fix for a review finding on #2746 | live |
| [#2755](https://github.com/u2giants/theoracle/pull/2755) | Step accept, undo rows removed after 14 days, a cut count refused, undo right after a recount | live |
| [#2849](https://github.com/u2giants/theoracle/pull/2849), [commit](https://github.com/u2giants/theoracle/commit/a4ea288a811be714ba7972bc86f76db22024cd26) | A join leaves dismissed and very long question lists alone | **merged, not live** |

**Not done:** no join, move or undo has ever run on live data. `cmap.entity_repair` was empty at 7:15 PM EST on December 26. A first join job (`e5c64710`) was queued that evening and cancelled before it started.

**The count of December 25** (jobs `5cb80356`, `e24a785d`, `3895cd58` in `cmap.job`):
- Same name: 88 groups, 101 entries to fold in. About 5 groups look wrong, and about 8 entries rest on a bare first name only.
- First names: 183 with moves, 98,949 mentions. About 7,700 of those are unclear, and some entries are not people.
- Sample read by hand: 199 mentions, none wrong.

The code is [repair.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/resolve/repair.py) (count) and [repair_write.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/resolve/repair_write.py) (steps; the payload fields are there). Tests: [test_resolve_repair_write.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/tests/test_resolve_repair_write.py).

**Private details** (entity ids of the first group, their saved state, the names to leave out) are not here, because the repository is public. They are in the file `520-g3-first-join.md` in the side-session notes of the closed coordinator on edge-dev4. Without that file, rebuild them as in step 2.

## 4. What did not work

- **Joining on live version `4fab5e7c`.** The join replaced the old id in every question that lists it, and questions about a whole area list very many entities. The first five pairs would have rewritten about 156 million ids, an estimated 10 to 15 GB. #2849 fixes it. The small test data had hidden it.
- **An undo that restores a row only if it is exactly what the join wrote** (#2756). After a recount the surviving entry kept the recounted departments and role. #2755 puts both back and keeps only what an administrator changed.

## 5. Root causes and key findings

- Undo does not bring descriptions back. They are written again.
- The report lists hold at most 200 groups and 200 names. The steps refuse a list that was cut.
- The count reports of December 25 lack the ids that the **move** step needs. Joins can use them; moves need a new count.
- The worker skips `resolve` jobs while the day's Muse limit ($36, resets at midnight EST) is reached. Joins are `resolve` jobs.
- Cost, estimated: about 400 descriptions, $0.20 of Muse; about 200 reports, $0.35 to $1 on the report model.

## 6. Exact next steps

1. Ask the release owner to release #2849. *Done when* the live version contains its commit.
2. Prepare the first group: joins only, five pairs, from count job `3895cd58`. Leave out wrong, first-name-only and doubtful pairs. Read the state of the ten entries just before (counts and hashes). *Done when* it is saved outside GitHub.
3. Ask the release owner for a go, then let **them** queue the join. Conditions: no `project` or `communities` job is running, and they hold the `project` job that the join queues until the undo is proven. *Done when* the job result shows five joined and the kept entries hold the mentions of both.
4. Have the undo queued (`"step":"undo"`, `"of"` the join job) and compare with step 2. Descriptions are expected to differ. *Done when* everything else is the same.
5. Join again, check, then use the step `accept`. Go on in groups of five. Compare listed with total each time. *Done when* a new count lists only the pairs left out on purpose.
6. Ask for a new count, then run the moves with the same check and undo on the first group. Leave out entries that are not people, and unclear ones: they go on a list to look at. A pair with more than 1 in 50 wrong is not moved as a whole. *Done when* a new count shows only those left out.
7. Clear the names from the count reports in `cmap.job`. *Done when* no count job holds names.
8. Set row G3 to done in the plan and update [#520](https://github.com/u2giants/theoracle/issues/520). *Done when* both match.
9. When new calls arrive, check the first 10 by hand for private talk that got through. Counts only in any report. None had arrived by December 25, 8:06 AM EST. *Done when* 10 are checked.

**Rows that wait on something else:** E3 (section 0, and `graph/project.py` is held); F3 quiet hours (the directory holds no office or time zone); F5 and H3 (staff contact is off); H5 (section 0); G4, I3, J2 and J3 (need a first real use, and for J3 a month after it); I4 (deferred). J2's case of numbers lost from an answer belongs to the answers workstream.

**Separate issue:** [#2852](https://github.com/u2giants/theoracle/issues/2852), dismissed questions keep 65 million ids. Clear nothing before its open points are settled.

## 7. Constraints and gotchas in force

- No deploy, drain or queued repair job except through the release owner. Send them each merge commit.
- Undo is proven on the first group before the second group runs. Undo rows live 14 days at most.
- Live reads: small, indexed, read-only, one at a time, through the Supabase connector. Never the session pooler (port 5432).
- Held files, not to be edited without the release owner's agreement, under `apps/brain/brain`: `passage_index.py`, `questions.py`, `db.py`, `worker.py`, `__main__.py`, `graph/project.py`, `graph/communities.py`, `resolve/resolve.py`, `intake/retract.py`, `intake/collect.py`, `intake/clickup_restore.py`.
- Nothing private in GitHub: no names, message text or call dates.
- Never merge on red. Send nothing to staff for this work.

## 8. Access and environment

- GitHub through `gh` as `u2giants`; the live database through the Supabase connector; secrets only in the 1Password vault `vibe_coding`. No credential is needed for the steps above.
- The brain's tests need their own Postgres and FalkorDB, see [apps/brain](https://github.com/u2giants/theoracle/tree/main/apps/brain). Run `test_resolve_repair_write.py`, `test_resolve_repair.py`, `test_functions.py` and `test_schema.py`.
- Start fresh from `main`. No branch is left to resume.

## 9. Open questions and risks

- The live join has never run, so its time is unknown. Reading the question lists for one person took 1.6 seconds.
- A question about a whole area can still list an entry that a join removed, because #2849 leaves those lists alone.
- Agreed with the release owner by December 26: undo rows go after acceptance, or after 14 days at most; entries that are not people go on a list, not into this repair.
