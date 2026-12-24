---
issue: 768
status: OPEN
owner: claude/close-nested-coordinator-5 (Oracle coordinator 5; the next coordinator takes it over)
---
# Close-nested: Oracle evidence refactor coordinator 5 (#768)

Written 9:28 PM EST Dec 17, 2026, on edge-dev4. Replaces the coordinator 4 handoff, which this change deletes.

## 0. Business decisions only the owner can make

Put both of these to Albert in one message before starting work.

1. **Blocks Tasks 7 to 9.** Mark the trial questions Correct or Incorrect, with a reason when Incorrect. 1 of 40 was marked at 9:20 PM EST Dec 17. He has the private page link. Recommendation: mark them in one sitting, by department.
2. **Recoverable if guessed.** Does ColdLion bill each order line after that line's delivery proof, or the whole order at once? Recommendation: per line, which is how Oracle works today.

Task 5 will give him a readable list of cases where Licensing approved production alone. Do not ask him to review it before that list exists. The saved version holds only record numbers.

**Already settled, do not re-ask:**
- Only Albert or Sales may start production before the licensor's approval. Licensing must bring each case to them (Dec 17, [popcre/shared-db#7797](https://github.com/popcre/shared-db/pull/7797)).
- ColdLion invoices only after delivery proof arrives (Dec 13, rule OPS-3).
- Oracle must understand who asks whom and why, fix causes and leave people little work (Dec 17, [AGENTS.md section 0](https://github.com/u2giants/theoracle/blob/main/AGENTS.md)).
- No question approver or employee is contacted until Albert has reviewed (Dec 13).
- An RFQ number (MQZ00-xxxx) is not an item number, and no link exists before the Item Details quoting stage. Do not build one by guessing.
- The four blank Coolify settings are gone. No Coolify token is needed.
- Exhausted direct AI credit is normal. Never ask for a top-up.

## 1. What this application is

Oracle is the private company brain of POP Creations, a licensed home-decor company. It reads company email, Teams chats, ClickUp, DesignFlow (product workflow) and ColdLion (orders and invoices), and answers staff questions with evidence. Code: [u2giants/theoracle](https://github.com/u2giants/theoracle). The web app runs on Vercel. The "Brain" service runs on Coolify as `oracle-brain` ([health](https://oracle-brain.designflow.app/health)). Its data is in Supabase, schema `cmap`.

The work follows [the evidence plan](https://github.com/u2giants/theoracle/blob/main/plan_oracle_evidence_refactor.md). Its STATUS table is the record of progress. Issue: [#768](https://github.com/u2giants/theoracle/issues/768).

## 2. What we set out to do

Coordinate, without doing task work, the steps left by coordinator 4: a release owner, finishing C3, then D1, D2 and E1. Albert added the 40-question trial, the decisions queue, the repeated email expiry, R1 (every person's role, who asks whom and why) and the licensor-approval rule. He then asked to close the whole tree.

## 3. Current state (9:28 PM EST Dec 17)

Live Brain: [dc000908](https://github.com/u2giants/theoracle/commit/dc00090827967d1f8915447f06e29316245ed3f8), healthy. Nothing on `main` is waiting to be released. No release slot, drain, database claim or lock is held.

### Tree closed

| Session | Final state | Branch |
|---|---|---|
| Oracle release owner 3 | closed, no handoff file | no commits; worktree left clean |
| Oracle C3 finish | closed, C3 done | landed (#1828) |
| Email access keeps expiring | closed, fix live | landed (#1830) |
| Oracle decisions backlog | closed, no bug; a one-time burst that drained | no code |
| A2 40-question build (original) | closed | landed (#1834, #1835) |
| A2 40-question build (fork, independent auditor) | closed, handoff below | landed (#1841, #1851) |
| R1 who asks whom | closed, R1 live | landed (#1843, #1844, #1845) |
| Licensor-approval rule | closed, rule Settled | landed (popcre/shared-db#7797) |
| Oracle D1 | closed, never started because it is blocked | no commits; worktree left clean |

### Landed (each checked as merged on GitHub)

- [#1828](https://github.com/u2giants/theoracle/pull/1828): C3 closed. Mail missing before the window went from 231 to 0.
- [#1830](https://github.com/u2giants/theoracle/pull/1830): a single email login refusal now renews the login. Live 4:50 PM EST Dec 16. One brief failure of unknown cause followed at 5:02 PM EST; clean for the 28 hours after it. [#1829](https://github.com/u2giants/theoracle/issues/1829) is closed.
- [#1834](https://github.com/u2giants/theoracle/pull/1834), [#1835](https://github.com/u2giants/theoracle/pull/1835), [#1841](https://github.com/u2giants/theoracle/pull/1841): question trial built and sealed; owner's core intent and step R1 added.
- [#1843](https://github.com/u2giants/theoracle/pull/1843), [#1844](https://github.com/u2giants/theoracle/pull/1844), [#1845](https://github.com/u2giants/theoracle/pull/1845), [popcre/shared-db#7816](https://github.com/popcre/shared-db/pull/7816): R1 live 3:22 PM EST Dec 17.
- [popcre/shared-db#7797](https://github.com/popcre/shared-db/pull/7797): the licensor-approval rule.
- [#1806](https://github.com/u2giants/theoracle/issues/1806): the four blank Coolify settings were deleted Dec 15 and rechecked in the Coolify page at 9:15 PM EST Dec 17. This change deletes that finished handoff too.

### Open tasks

Give each session its subsection word for word. Task 1 starts first. Section 6 gives the order for the rest.

#### Task 1: Oracle release owner 4 (start first)
- Goal: one session owns every Brain release.
- State: the slot is free and not draining.
- Next action: read the "Release steps" in [docs/deployment.md](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md), confirm `GET /worker/drain` shows `draining:false`, then take requests.
- Rules not in that document: at most one release an hour unless the coordinator approves an outage exception. Never release until the brain tests and the "Brain image" run for the exact merge commit are green. A release restarts the linking job chain, which is expected. When waiting for a slot, set a real background wake-up.
- Done-when: never on its own; it wraps up when the coordinator says.
- Issue: #768. Resume: fresh from main.

#### Task 2: ClickUp login refused (urgent)
- Goal: get ClickUp data flowing again.
- State: every attempt since 1:54 PM EST Dec 17 fails with HTTP 401 (13 in a row at 9:03 PM EST). Email and Teams are healthy. Not diagnosed.
- Next action: test the stored ClickUp token with ClickUp's current-user call, using the 1Password reference and never printing the value. Then compare it with what the Brain uses. If the token is dead, look for another valid ClickUp token already in `vibe_coding`; if none exists, report exactly what is missing.
- Done-when: ClickUp is `healthy` in `cmap.connector_state`, two clean cycles have run, and the gap since 1:54 PM EST is filled.
- Issue: [#1848](https://github.com/u2giants/theoracle/issues/1848). Resume: fresh from main. Release through Task 1.

#### Task 3: DesignFlow item-journey update failing
- Goal: the `designflow_journey_sync` job completes again.
- State: last completed Dec 5. All 15 runs from Dec 13 to Dec 17 failed with "permission denied for table licensingMilestone".
- Next action: load `shared-db-change`, claim a read-only grant for the Oracle reader on just that table, following [popcre/shared-db#7816](https://github.com/popcre/shared-db/pull/7816). It reaches production only through the automatic promotion.
- Done-when: one scheduled run completes with rows written.
- Issue: [#1849](https://github.com/u2giants/theoracle/issues/1849). Resume: fresh from main.

#### Task 4: two background jobs time out
- Goal: `communities` and `function_assign` complete reliably.
- State: in five days they hit the database time limit 68 and 93 times. Last completions: 5:22 AM EST Dec 16 and 9:02 AM EST Dec 17.
- Next action: find the slow query in each with a read-only query plan, then fix the query or index. Do not only raise the limit.
- Done-when: each completes two runs in a row on live data.
- Issue: [#1850](https://github.com/u2giants/theoracle/issues/1850). Resume: fresh from main. Release through Task 1.

#### Task 5: readable list of production started without Albert's or Sales' approval
- Goal: a private list Albert can read and act on.
- State: 48 mail threads from Nov 17 to Dec 16 show Licensing giving internal approval itself. Albert's earlier approval is recorded for 1 product line, 1 item was raised to him with no outcome in the mail, and none show Sales first. Many threads repeat one running log, so there are fewer real products. Counts are [on #768](https://github.com/u2giants/theoracle/issues/768#issuecomment-7814506060).
- Next action: read the threads from `cmap.intake_item`, read-only, and merge repeats into one line per product: item or product line, licensor, date, what was approved, and whether Albert or Sales appears before it. The thread ids are in `internal-approval-cases-2026-12-17.md`, in coordinator 5's private shared notes folder on edge-dev4. If that is gone, rebuild the list from mail in that period where Licensing staff first issue an internal approval.
- Done-when: Albert has the list as a private page, and #768 has the corrected distinct count. Contact no one. No names in public.
- Issue: #768. Resume: fresh from main.

#### Task 6: A2 independent auditor (marks, pilot run and grading)
- Goal: finish A2 and deliver a pass or fail on the 40-question pilot.
- Brief: [the auditor handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-18T0222Z-edge-dev4-claude-768-a2-question-review.md). Follow its section 6.
- The session must be new and independent. It must never have built or tuned Oracle. The coordinator must not open the page, the questions or the answers.
- Start now with its steps 1 and 4, which do not need the marks. Steps 2 and 3 need Albert's marks.
- Pilot pass: at least 34 of 40, plus the delivery, history and priority checks in section 10 of the plan.
- Done-when: the plan's A2 row is updated and the gate records a pass or fail.
- Issue: #768. Resume: fresh from main.

#### Task 7: D1 filtering and extraction trials (after: Task 6 passes)
- Goal: a blind comparison of today's model against each added step, on identical inputs.
- State: not started; nothing is prepared.
- Next action: re-read D1 in section 9 and all of section 10 of the plan, then run the trials.
- Done-when: the D1 row is ✅ with live evidence on #768, and the comparison is logged under `evals/bakeoffs/` with the `bake-off-log` skill. Unsuccessful candidates stay unselected.
- Issue: #768. Resume: fresh from main. Release through Task 1.

#### Task 8: D2 optional connectors and training (after: Task 7)
- Goal: trial, or reject with evidence, the optional additions in the plan's D2 paragraph.
- State: not started.
- Next action: name a specific remaining gap first, then compare on identical fixtures as that paragraph says.
- Done-when: the D2 row is ✅ with experiments or an evidenced rejection on #768.
- Issue: #768. Resume: fresh from main.

#### Task 9: E1 independent business acceptance (after: Tasks 7, 8, 10 and 11)
- Goal: two snapshot passes and one live pass, judged by the independent auditor.
- State: not started.
- Next action: confirm the auditor's independence and the A2 seals, then follow the plan's E1 paragraph.
- Done-when: the E1 row is ✅ with priority and exception results by group.
- Issue: #768. Resume: fresh from main.

#### Task 10: finish B3, attachments and changing conversations
- Goal: close the plan's B3 row.
- Next actions:
  - Prove a late reply reopens a dropped conversation. The query that returned 0 rows on Dec 13 returned 160 at 9:17 PM EST Dec 17: `cmap.intake_thread` where `verdict='pending'` and both `input_digest` and `gate_reason` are set. Check a few against their source, then record the proof.
  - Teams shared-file links are refused to the app (158 recorded gaps). Find the missing Microsoft file permission.
  - Check the 381 messages filed under another conversation id.
  - Settle quarantine scope for file sources.
- Done-when: the B3 row is ✅, or only a named outside block remains.
- Issue: #768. Resume: fresh from main. Release through Task 1.

#### Task 11: finish B4, C1 and C2 (after: Task 3)
One session, in this order, because these steps share files.
- **B4, product journey proof:** read [its handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-14T1554Z-edge-dev4-claude-oracle-b4-pod-and-reopen.md).
  - The costing and shipped-quantity access it waited for has landed ([popcre/shared-db#7659](https://github.com/popcre/shared-db/pull/7659) merged, popcre/shared-db#7661 closed as completed). Confirm both work live.
  - Customer receipt stays blocked until ColdLion ships its receivings feed, expected late December 2026 or early January 2027. Oracle's side is built and switched off.
- **C1, company-wide advice:** the ranked first action is still dropped as unverified. Linking runs do complete since [#1763](https://github.com/u2giants/theoracle/pull/1763), latest 9:23 PM EST Dec 17, so strike that item from the plan row.
- **C2, screens:** the restricted-employee check needs a test login, which the AI creates in a test environment. Add the calculation-reference view after C1. Two evidence lookups still time out under load; see Task 4.
- Done-when: each row in the plan's STATUS is ✅, or only a named outside block remains.
- Issue: #768. Resume: fresh from main. Release through Task 1.

#### Task 12: R1 follow-ups
- Goal: keep R1 current without people doing work.
- State: live. Roles are known for 163 of 183 staff and 2,074 of 3,587 outside people.
- Next action, in order: merge one person who appears under several identities; schedule the job that collects and profiles people; work down the unsettled roles in `cmap.party_open_role_v` from evidence, asking Albert only about the few that evidence cannot settle.
- Done-when: the scheduled job has run twice unattended, and the plan's R1 row shows the new counts.
- Must not see the auditor's questions or answers.
- Issue: #768. Resume: fresh from main. Release through Task 1.

#### Task 13: advisory review fixes are piling up
- Goal: the automatic fixer closes its own work again.
- State: 94 review-finding issues and 30 automatic fix PRs are open. At least one, [#1791](https://github.com/u2giants/theoracle/pull/1791), opened Dec 14 and shows as mergeable with its main checks passed.
- Next action: find why the fixer's green PRs are not merged and fix that cause. Fix only Blocking findings. These never hold up the plan.
- Done-when: the fixer merges a green PR by itself and the count falls.
- Issue: open one for the fixer if a search finds none. Resume: fresh from main.

### Child handoffs

- [A2 independent auditor](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-18T0222Z-edge-dev4-claude-768-a2-question-review.md)
- [B4 and B3 reopen proof](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-14T1554Z-edge-dev4-claude-oracle-b4-pod-and-reopen.md), from an earlier session and still open

The other children wrote none; their open work is above.

## 4. What did not work

- **Trusting an old handoff.** The coordinator 4 file called the Coolify cleanup blocked after it was done, and coordinator 5 asked Albert for a token he did not need. Check the issue's last comment before repeating a blocker.
- **Asking Albert to review a list nobody had opened.** It held record numbers only. Open any item before handing it to him.
- **306 trial questions sorted by the asker's department.** Albert rejected them as treating the symptom. See R1 and the auditor handoff.
- **Starting sessions on a turn begun by another session.** The app refuses `user_asked` then, and Albert did not see the proposal cards. Start sessions on a turn Albert begins.
- **Renaming a child "closed." before its wrap-up finished.** Albert requires wrap-up first.
- **Releases outside the release owner.** Another chat released #1822 on Dec 16 and restarted a running job. A note on #768 asks all sessions to use the release owner.
- The Exchange access-withdrawal test was not enforced after 85 minutes (Dec 14). It is recorded as unproven; do not retry it as a live control.
- Reading Coolify logs with the observer token is refused. Use the error column of `cmap.job`.

## 5. Findings

- A one-time login refusal could park a data source. Email now renews its login. ClickUp's failure may be different: check the token first.
- A success clears the stored error, so the cause of a brief failure is lost. That is why the 5:02 PM EST Dec 16 email failure cannot be explained.
- One lesson from a correction can be applied too widely: the first R1 lesson relabelled named staff as automated. Lessons now apply only where a person's own messages fit.
- In `cmap.job`, look up old jobs by id. Searching by time and kind missed rows.

## 6. Next steps

1. Put section 0 to Albert in one message. It worked when both questions are in front of him.
2. Start Task 1. It worked when it reports the slot free.
3. Start Tasks 2, 3, 4, 5, 6, 10, 12 and 13 side by side. It worked when each has its own branch.
4. Start Task 11 when Task 3 is verified. It worked when Task 3's job has completed live first.
5. Start Tasks 7, 8 and 9 in order as each prerequisite is verified. It worked when its STATUS row is ✅.
6. When each child finishes: check its claims on GitHub, have it run wrap-up, then add `closed.` to the front of its title. It worked when the title shows it.
7. When all are done, run close-nested again. It worked when no task carries forward.

## 7. Constraints

- The coordinator does no task work. Children are Opus 5.5 at low effort, one per task.
- Every time is quoted in EST. Secrets stay in 1Password `vibe_coding`.
- Never scan on the session pooler (port 5432). Use the Supabase connector or port 6543.
- Never merge with a failing check. Brain releases go only through the release owner.
- This repository is public: no staff names, questions, answers or mail content.
- Say "approval", never "sign-off". Users never see mailboxes or single emails.
- A child with no progress for 30 minutes is re-routed.

## 8. Access and environment

- GitHub login `u2giants`. On edge-dev4 the Supabase connector for Oracle (read-only), 1Password, Coolify and Chrome were connected.
- Live job and source state: `cmap.job` and `cmap.connector_state`.

## 9. Risks

- Tasks 7 to 9 wait on Albert's marks. If many are rejected, the trial set changes before it runs.
- ClickUp stage timing in R1 goes stale until Task 2 is done.
- Full acceptance stays open while customer receipt depends on ColdLion.

Delete this file when a later coordinator handoff replaces it, or when Tasks 1 to 13 are done.
