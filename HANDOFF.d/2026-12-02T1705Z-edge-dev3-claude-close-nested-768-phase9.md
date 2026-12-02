---
issue: 768
status: OPEN
owner: claude/theoracle-coordination-handoff-e71abb (coordinator chat 73722e12-bc5f-4353-93e6-88ff646f7ed2, edge-dev3)
summary: "Close-nested coordinator handoff for Oracle #768: 26 of 28 steps live, Phase 9 code live but empty, order-row access not yet in production."
kind: handoff
read-when: coordinating or finishing issue 768 (Phase 9, product trace, pending live proofs)
---

# Coordinator handoff: Oracle #768 after the 2026-12-01/02 implementation run

Tracking issue: https://github.com/u2giants/theoracle/issues/768
Plan (read its STATUS table first): https://github.com/u2giants/theoracle/blob/main/plan_context_layer_and_messy_stream_brain.md
All times are EST (New York), 2026-12-02 unless stated.

## 0. Business decisions only the owner can make

Put the whole list to Albert in ONE message before starting work.

**Not part of the remaining build, and nobody is on it**

1. **Who tells the department heads to approve their test questions?** The automatic quality check (https://github.com/u2giants/theoracle/issues/546) fails only because 0 of 45 test questions are approved. All 45 are sorted by department and visible to approvers on the eval page of https://oracle.designflow.app. Recommendation: Albert tells the approvers himself (a one-line note with the page link); Oracle has no notification feature for this and none should be built just for it. Blocks: the quality check going green. Asked twice on 2026-12-02 (10:01 AM and later), not answered.
2. **Which system is the system of record for each kind of fact?** Step 3.2 is live with 0 authority rules. Recommendation: defer until the product trace is working, then decide per record type. Blocks nothing today; conflicting sources are shown side by side until then.

**Already settled — do NOT re-ask**

- 2026-12-02 8:15 AM — Albert, exact words: "Yes, grant read access", answering "may Oracle be given read-only access to sales orders, production orders, milestone schedules and licensing status in the shared database?". Read-only, those record kinds only.
- 2026-12-02 8:20 AM — Albert, exact words: "i added voyage-4-lite to the guardrail, but i didn't see 2 of them so i added the only one i saw. openai and anthropic models should be going through the direct APIs. GLM models should first go to our GLM subscription and only if that fails should it go to the cheapest provider on openrouter". The OpenRouter guardrail is deliberate. Never change it or work around it.
- 2026-12-01 — per-department approver list for test questions supplied by Albert. Names stay out of this public repo; they were entered at runtime through the admin route (13 departments, 15 entries, 9 people).
- Staff review of answers comes last, after all accuracy work (standing ruling).
- Decisions stay out of answers until a 50-record accuracy sample passes (plan rule).

## 1. What this application is

The Oracle is POP Creations' "company brain": it reads the company's messy sources (ClickUp, email, meetings, files, structured exports), builds a company map (people, roles, departments, flows, decisions) and answers staff questions with citations. Repo `u2giants/theoracle`.

- Brain service (Python): https://github.com/u2giants/theoracle/tree/main/apps/brain — live at `https://oracle-brain.designflow.app` (Coolify). Health: `/health` returns `{"ok":true,"db":true,"graph":true}`.
- Web app (Vercel): https://oracle.designflow.app. MCP endpoint for outside AI tools: `https://oracle.designflow.app/api/mcp/mcp` (the brain serves `/mcp`; anonymous calls get 401).
- Data: Postgres (Supabase) schema `cmap`, FalkorDB graph, models through direct OpenAI and Anthropic APIs, GLM subscription, and OpenRouter for the rest (embeddings `voyageai/voyage-4-lite`, 1024 dimensions).
- Order, production-order, milestone and licensing records live in the separate shared POP database, governed by `popcre/shared-db`.

## 2. What this session set out to do, and why

Albert's instruction (2026-12-01 10:09 PM): act as coordinator only, assign all work to Opus 5.5 low sessions, continue #768 from the latest main, start at Step 1.1, follow each step's tests, and "Verify that Oracle can trace one real product across two departments and an outside partner, cite each handoff, and identify missing evidence. Keep private records off GitHub. follow this through all the way to then end and implement everything."

Business goal: Oracle should be able to follow a real product from order through production to shipment across departments and an outside partner, with evidence for every handoff, and say what evidence is missing.

## 3. Current state — what is true right now

**Landed and live (26 of 28 plan steps marked done).** Steps 1.1–8.3 are merged, deployed and marked done in the plan's STATUS table, each with a verification page under https://github.com/u2giants/theoracle/tree/main/docs/verification. A per-phase list of still-pending proofs is in https://github.com/u2giants/theoracle/issues/768#issuecomment-7341814640.

**Model outage fixed and closed.** https://github.com/u2giants/theoracle/issues/801 is CLOSED. PRs 859, 862, 865, 866, 877 merged. Answers with sources work on the web and through MCP; answer-trace rows are written for both surfaces; the nightly matching (resolve) job succeeds; the communities rebuild finished 10:13 AM with a level-2 company-wide report at map version 64; the company constitution has its first draft (1 row). The `read_source` backlog was draining (63 done, 4,192 queued at 11:22 AM). 113 stale duplicate whole-company jobs (36 communities, 40 process_pass, 37 evaluate; created Nov 12–Dec 2) were cancelled and marked with an error starting `superseded:`; the newest copy of each kind was kept. Details on #768.

**Phase 9 (Steps 9.1 and 9.2): code merged and live, but showing no data.**
- PRs merged: 867 (9.1 and 9.2, MCP capability #10, journey view), 868 (production order to factory link), 872 (worker runs `order_history_sync` and `process_mining` jobs ahead of the bulk backlog; commit `68591736`, released 11:04 AM).
- Tests: 1,080 brain tests and 23 of 23 map browser tests passed on main.
- Live checks so far: MCP `tools/list` returns exactly 5 tools; capability `get_process_reality_and_conformance` answers without error with `slices=[]`; the web page `/map/flows` shows "Observed Reality vs. Ideal Flow", the toggle, the "80% — main roads" slider and "No process records yet."
- STATUS rows 9.1 and 9.2 are still `⬜ open` — correct, because nothing real has been shown.
- NOT confirmed: that the website runs the latest commit.

**Why Phase 9 is empty — the one real blocker.** Oracle's reader login (`oracle_directory_reader`) can now open the seven order tables (grant landed in production 10:42 AM via https://github.com/popcre/shared-db/pull/7379, MERGED), but those tables have row-level security and no rule lets that login see rows, so every table returns 0 rows (the order history table alone holds about 117,800). The import ran at 11:04 AM and read 0 orders.

**The fix for that is written but PARKED, not merged.** https://github.com/popcre/shared-db/pull/7396 — one SELECT-only policy per table for Oracle's reader, migration version `20261225160100`, branch `claude/oracle-reader-rls-policies`, head commit `185558993`. State verified 12:00 PM: PR CLOSED (parked for this close-out, branch kept, never merged). It had entered the merge queue at 11:58 AM; its only failing check at that time was an advisory one. Its tracking issue https://github.com/popcre/shared-db/issues/7378 is CLOSED and its claim released (signed note: https://github.com/popcre/shared-db/issues/7378#issuecomment-7352738506). The duplicate PR https://github.com/popcre/shared-db/pull/7395 is closed.

**Phase 9 gate numbers (live): unmet.** `cmap.process_coverage` holds 33 rows, all single-snapshot ClickUp task cases marked partial, 0 order rows, 0 complete cases. A local trial run by an earlier worker against a copy met the gate (382 complete orders over 364 days) — that is not live evidence.

**Background jobs.** Two function-assignment jobs interrupted by the 11:04 AM release were requeued by the worker's startup sweep (it waits 180 seconds after boot on purpose). Saved labels rose from 52,872 to 67,690 by 11:58 AM. https://github.com/u2giants/theoracle/issues/875 was closed as not a defect.

**Commit/push/deploy status.** Everything described as merged is on `main` (tip `db30eb05` at 12:00 PM) and deployed. This coordinator session made no code changes. No theoracle PR is open.

## 4. Everything we tried that did NOT work

1. **First grant PR ejected from the shared-db merge queue** (#7379): another change had already used its migration version number. Fixed by re-numbering. Always check the version is unused before queueing.
2. **Production promotion of #7379 failed once** (10:18 AM) on a truncated GitHub reply while the system was pausing other merges. The system retried itself (it re-checks hourly at 23 minutes past). Never re-run a failed promotion run by hand — shared-db rules forbid it.
3. **Table grant without row rules** (#7379): SELECT and schema USAGE alone were not enough because the tables have row-level security. The import "succeeded" with 0 rows. Always verify row counts as the consuming login, not just the grant.
4. **Row-rule PR written with dynamic SQL** (#7396 first commit `b175b130`): the required "SQL migration guards" check rejects `execute format(...)` unless a hash-bound sidecar file accompanies it. Rewritten as static statements, one `if to_regclass(...)` block per table (commit `185558993`); the local detector then found 0 markers.
5. **"GitHub is not starting checks" false alarm** (#7395): the `pull_request` checks simply started about six minutes late. A second PR (#7396) was opened in the meantime; the duplicate had to be closed. Wait before re-opening.
6. **Order import queued behind ~4,276 older jobs** on a strict first-in-first-out lane (about 160 jobs an hour, so a 27-hour wait). Fixed permanently by PR 872.
7. **No way to start the order import early.** The app has no endpoint for it. `order_history_sync` re-queues itself 6 hours after its last run (last run 11:04 AM, so about 5:04 PM, and it will read 0 rows again unless the row rules are live). The sanctioned early path is a normal release (drain, redeploy, undrain); check whether startup calls `maybe_queue` in https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/worker.py.
8. **Checking stuck jobs too soon after a restart.** The orphan sweep waits 180 seconds after boot; a check at 60 seconds looked like a defect and was not.
9. **Releasing while a long job runs.** Twice a release interrupted function-assignment jobs. They requeue and keep finished work, but label counts dip while a job is mid-rewrite (the job deletes and rewrites each chunk's automatic labels). This is expected; hand-entered labels are never touched.
10. **Coordinator could not start sidebar sessions on automated turns.** Session-start is refused unless the turn is typed by the user; background helpers were used instead. Helpers ran out of context after roughly 100–150 tool calls each on Phase 9, so the Phase 9 work passed through five helpers. Keep briefs narrow.
11. **OpenRouter guardrail suspected as the fault** (#801): it was deliberate. The real fault was Oracle routing OpenAI and Anthropic models through OpenRouter.
12. **Shared-db close-out check does not pass cleanly.** `ai-shared-db-closeout-check` for this session returns `blocking_claims: []`, `blocking_stages: []` but `ok: false` with "GitHub returned a malformed claim issue" (three runs, 11:58 AM–12:00 PM). The malformed issue was not identified. The release-and-park command also refused on #7378 because that claim recorded no owner, so the helper closed the issue with a signed note instead.

## 5. Root causes and key findings

- Oracle had no order, order-line, production-order or shipment data at all; that is why the event log had 0 object links and 0 complete cases. The source is the shared POP database: sales order history lines with their pick-ticket and invoice references, production orders and lines, milestone schedules, and licensing status. Join key: customer PO. Seven tables.
- Access to that data needs two layers in `popcre/shared-db`: table grants (done, live) and row-level read rules (written, parked).
- Phase 9 has a hard gate in the plan: at least one (object type, function) slice with 30 or more complete qualifying cases AND either 14 or more days of coverage or a reconciled timestamped export. The code was allowed to merge only because the local trial met it; the live numbers must still be recorded.
- MCP capability #10 is registered in https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/api/mcp_capabilities.py; `CAPABILITY_NAMES` in the MCP tests is now 10.
- The eval quality check grades only approved questions; with 0 approved it has nothing to grade and fails. Approvers see all questions but can approve, edit or retire only their own department's (proven live with a refusal).
- "Retry failed jobs" in the admin page requeued about 116 copies of whole-company jobs, which is what clogged the lane. A fix is planned and partly written: https://github.com/u2giants/theoracle/blob/main/plan_retry_failed_dedupe.md.

## 6. Exact next steps

Do them in this order. Tasks 2–4 depend on Task 1. Tasks 5–7 are independent of 1–4 and of each other.

### Task 1 — Let Oracle's reader see rows in the seven order tables (popcre/shared-db)
1. Load the `shared-db-change` skill. Re-claim the seven policy objects and migration version `20261225160100` on https://github.com/popcre/shared-db/issues/7378 (reopen it with a signed note quoting Albert's exact words from section 0).
2. Reopen https://github.com/popcre/shared-db/pull/7396 from branch `claude/oracle-reader-rls-policies` (head `185558993`); confirm the version number is still unused on current main; queue it.
3. Let the automatic promotion carry it to production (re-checks hourly at :23). Never re-run a failed promotion by hand.
4. Release the claim and close #7378 with `- [x] promotion delivered`.
You'll know it worked when: as `oracle_directory_reader` in production, all seven tables return more than 0 rows (the order history table about 117,800).

### Task 2 — Rerun the order import and record the gate (after Task 1)
1. Trigger `order_history_sync` through the app: either wait for its own 6-hour re-queue or take a release slot (drain, redeploy brain, health check, undrain). Note in the release notes that function-assignment jobs requeue themselves after 180 seconds.
2. Confirm `order_history_sync` then `process_mining` complete.
3. Post the real `cmap.process_coverage` numbers on #768 (counts only).
You'll know it worked when: #768 shows at least one slice with 30 or more complete cases and the coverage span, or states exactly which evidence is missing. If the gate is not met, stop and report; do not flip Phase 9 rows.

### Task 3 — Prove Steps 9.1 and 9.2 live (after Task 2)
1. Call capability `get_process_reality_and_conformance` through the MCP endpoint and confirm it returns real slices with provenance.
2. Open `/map/flows` logged in; verify the journey view visually with real handoffs; confirm the website runs the latest commit.
3. Flip STATUS rows 9.1 and 9.2 by PR with evidence; tick the #768 checklist.
You'll know it worked when: the STATUS PR is merged and both rows read done with links.

### Task 4 — The real product trace (after Task 3)
Trace one real product across two departments and an outside partner, a citation for every handoff, missing evidence named. Real allocations only: never infer fulfillment across orders that merely share a vendor or SKU. Private detail stays off GitHub; post a redacted summary (counts and shapes) on #768.
You'll know it worked when: the redacted summary is on #768 and Albert's verification sentence in section 2 is satisfied.

### Task 5 — Phase 1 24-hour clean collection check (not before Dec 2, 11:59 PM)
Run the query and pass rules in https://github.com/u2giants/theoracle/issues/768#issuecomment-7335849175; post a signed pass or fail on #768. If it falls short only because of time before the PR 802 deploy (1:35 AM Dec 2), restart the window from that deploy as the comment says. Expect the model outage (11:43 PM Dec 1 to about 9:00 AM Dec 2) to show in the window; say so.
You'll know it worked when: the signed pass/fail comment exists.

### Task 6 — Finish the retry-failed duplicate fix
Follow https://github.com/u2giants/theoracle/blob/main/plan_retry_failed_dedupe.md from Step 4 (PR, CI, merge, release, live proof). Its own handoff: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-02T1600Z-edge-dev3-claude-retry-failed-dedupe-plan.md. The plan says Steps 1–2 are done locally; confirm where that code is (a pushed branch or not) before anything else.
You'll know it worked when: the plan's done-list is complete and both files are deleted.

### Task 7 — Remaining pending proofs listed on #768
Work through https://github.com/u2giants/theoracle/issues/768#issuecomment-7341814640 now that models work: Step 5.4 citation binding on real answers, eval recall scoring once questions are approved, confirmation that the `read_source` backlog fully drained, and the decisions ledger (0 decision records; decisions-in-answers stay off until the 50-record accuracy sample). Also repair or explain the close-out check error in section 4 item 12.
You'll know it worked when: each line in that comment is ticked with evidence or carries a named blocker.

## 7. Constraints and gotchas in force

- Coordinator does no task work; workers are Opus 5.5 at low effort (Albert's instruction).
- Keep private records off GitHub: no customer, factory, licensor or staff names, no row dumps, no approver names. Counts and shapes only.
- Never change or bypass the OpenRouter guardrail. No hardcoded model names in adapters.
- Shared-database structure changes start in `popcre/shared-db`, claim-first, and reach production only through its automatic promotion.
- Production releases one at a time: drain, deploy via Coolify, health check, undrain. Wait 180 seconds before judging requeued jobs.
- Never push to protected `main`; branch and PR; the AI merges its own PRs. Sign GitHub posts. Reviews are advisory.
- No hand-written PR polling loops (a hook blocks them); use the bounded waiter.
- Do not infer fulfillment from shared vendor or SKU. A proposed identity match never merges records. Model comparisons stay off the live answer path.
- Phase 9 rows flip only on live evidence.

## 8. Access and environment

- GitHub: `gh` authenticated as `u2giants` for theoracle; shared-db work uses the same machine tooling.
- 1Password vault `vibe_coding` holds everything; never print values. MCP bearer token: item id `egs6lqy6x2nj52msyl2iixyuoy`, field `ORACLE_MCP_TOKEN`. Direct OpenAI, Anthropic and GLM keys are documented in https://github.com/u2giants/theoracle/blob/main/AGENTS.md (PR 877).
- Supabase MCP for the Oracle project is read-only for workers; production writes go through the app's own jobs and admin routes.
- Coolify deploys the brain; Vercel deploys the web app.
- Private working notes from this run (five Phase 9 notes, step handoffs, the Step 3.4 private audit) exist only on machine `edge-dev3` in the desktop app's side-session notes folder for coordinator session `local_59c64b77-439b-44e8-b1bd-ced8d8a8cf0e`. Everything needed to continue is restated in this file; the notes are optional detail.
- A preserved shared-db worktree for branch `claude/oracle-reader-rls-policies` exists on `edge-dev3`; the branch is pushed, so any machine can resume from GitHub.

## 9. Open questions and risks

- 2026-12-02: whether `order_history_sync` is queued at startup is unverified; if not, the early-trigger path needs the 6-hour re-queue or a small admin trigger.
- 2026-12-02: the 5:04 PM automatic import will read 0 rows again if Task 1 is not live by then; harmless, but it resets the 6-hour clock.
- 2026-12-02: the live gate may fail even with data (the local trial is not proof). If it fails, Phase 9 stays open and the missing evidence must be named.
- 2026-12-02: parking #7396 while it sat in the merge queue was a close-out decision by the coordinator's scope freeze, not a defect in the change.
- 2026-12-02: the Phase 1 window will likely show the model outage; the pass rules decide whether to restart the window.
- 2026-12-02: website version on Vercel not confirmed against main.
- Carried from the predecessor handoff (deleted in this change): PM4Py checks step counts, OCPA reconstructs order-line journeys, Splink evaluates candidate matches offline (it found no comparable candidates: 709 party records lack domain, address or ID), bpmn-js displays evidence-backed handoffs.

## Tree closed

| Session | Final state | Branch disposition |
|---|---|---|
| Coordinator (this file's owner) | closed; no code changes | this handoff branch, merged by PR |
| Step 1.1–1.3 worker | closed, all merged (785, 794, 802, 823) | landed |
| Step 2.1–2.3 worker | closed, all merged (788, 790, 791, 792, 814, 826, 857) | landed |
| Step 3.1–3.3 worker | closed, all merged (796, 798, 799, 803, 810, 815, 822) | landed |
| Step 4.1, 4.2, 8.1 worker | closed, all merged (811, 812, 813, 818, 828, 834) | landed |
| Step 5.1, 5.2 worker | closed, all merged (807, 831, 844) | landed |
| Step 6.1, 6.2, 8.3 worker | closed, all merged (805, 821, 825, 827, 833, 836) | landed |
| Helpers for 3.4, 5.3, 5.4, 5.5, 7.1, 7.2, 8.2, communities fix, issue reconcile | finished, all merged (841, 842, 837, 855, 858, 839, 843, 846, 850, 847, 854) | landed |
| Model routing worker (#801) | closed, all merged (859, 862, 865, 866, 877); no claims | landed |
| Order data / Phase 9 worker and four successor helpers | stopped at scope freeze; merged 867, 868, 872 and shared-db 7379; shared-db 7396 parked | shared-db branch `claude/oracle-reader-rls-policies` preserved |

Claims and locks held at close: none found (`blocking_claims: []`, `blocking_stages: []`), with the unexplained check error recorded in section 4 item 12. Stranded-promotion listing at 12:05 PM: 15 shared-db PRs carry the promotion-parked label, none of them from this tree (#7379 promoted; #7396 never merged); none carry promotion-held.

## Child handoffs

- Retry-failed duplicate fix: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-02T1600Z-edge-dev3-claude-retry-failed-dedupe-plan.md
- No other child wrote a `HANDOFF.d` file; their remaining scope is restated in section 6.

## Sub-agent blocks (shared-database work)

### Agent: order data / Phase 9 worker (sidebar session, then stood down)
- **Asked to do:** read grant, ingest, gate, Steps 9.1–9.2, product trace.
- **Actually did:** shared-db #7379 (table grants) opened and claimed on #7378; theoracle PRs 867 and the import code; full test run (1,080 passed).
- **Found:** local trial meets the gate (382 complete orders, 364 days).
- **PR / branch:** shared-db #7379 MERGED; theoracle 867 MERGED.
- **Worktree:** finished.
- **Deliberately did NOT do, and why:** release, live gate, trace — context full; stood down so only one writer touched #7379.

### Agent: Phase 9 helper 1
- **Asked to do:** land the grant, release, import, proofs, trace.
- **Actually did:** re-numbered #7379 after queue ejection; saw it promoted (10:42 AM) and verified table access; merged theoracle 868; released the brain 10:44 AM.
- **Found:** import stuck behind 4,276 jobs.
- **PR / branch:** shared-db #7379; theoracle 868. **Worktree:** finished.
- **Deliberately did NOT do:** reorder production jobs by hand (read-only access; correct).

### Agent: Phase 9 helper 2
- **Asked to do:** let the import run first; proofs; trace.
- **Actually did:** theoracle 872 merged and released 11:04 AM; import ran first.
- **Found:** import read 0 rows — row-level security.
- **PR / branch:** theoracle 872. **Worktree:** finished.
- **Deliberately did NOT do:** anything in shared-db (not its assignment).

### Agent: Phase 9 helper 3
- **Asked to do:** row rules, import, proofs, trace, requeue stuck jobs.
- **Actually did:** reopened #7378, reserved version `20261225160100`, opened #7395 then #7396; restarted the brain 11:18 AM; opened theoracle #875.
- **Found:** checks were late, not missing; orphan sweep waits 180 seconds.
- **PR / branch:** shared-db #7395 (later closed), #7396. **Worktree:** finished.
- **Deliberately did NOT do:** write to production job rows (refused by read-only tool; correct).

### Agent: Phase 9 helper 4
- **Asked to do:** land #7396, import, proofs, trace; then scope freeze.
- **Actually did:** closed duplicate #7395; rewrote the migration as static SQL (`185558993`); at freeze, parked #7396 (closed, branch kept), released the claim, closed #7378 with a signed note.
- **Found:** MCP and `/map/flows` respond correctly but empty.
- **PR / branch:** shared-db #7396 CLOSED unmerged, branch `claude/oracle-reader-rls-policies`. **Worktree:** live (resumable) on edge-dev3; branch pushed.
- **Deliberately did NOT do:** redeploy, rerun the import, flip STATUS rows — forbidden by the scope freeze and pointless without data.

Preview state: #7379 and the #7396 rehearsal ran through the shared-db automatic rehearsal only; no manual preview or production writes were made by any session in this tree.
