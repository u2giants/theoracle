---
summary: "Late samples are done. #768 Phase 4: the name check and standing rules are merged and wait for a release, the 6 rules, the clean-up and a new blind grade; Phase 5 waits for #1920 and #1921."
kind: handoff
status: OPEN
read-when: "Working on late samples (#2197) or the unfinished live proofs of phases 4 and 5 of #768."
issue: 768
owner: claude/fervent-rhodes-05b0ba
---

# Late samples (#2197) and the last proofs of #768

Updated December 31, 2026, 3:00 AM EST (first written December 30, 11:42 AM EST), on `edge-dev4`, by the Claude chat for Task 10 of the Oracle coordinator. It replaces the handoff of December 26, 7:29 PM EST, on the same work; everything still open there is carried here. This chat holds no shared-db claim (its one shared-db change was a document). [#2197](https://github.com/u2giants/theoracle/issues/2197) is closed with its proof. This file is finished when phases 4 and 5 of [#768](https://github.com/u2giants/theoracle/issues/768) are proven or live in another open handoff.

## 0. ⚠️ BUSINESS DECISIONS ONLY THE OWNER CAN MAKE

**Not settled, a wrong guess is recoverable. Check the questions page before asking:**

- **When is a sample's wait really a wait for an order?** Oracle calls the cause "not known" when our files went out more than 30 days after the approval with no customer's order in sight. An assumption. Recommendation: keep 30. Blocks nothing.
- **Delivery date for orders on DDP terms.** Q144 settles FOB, mDDP, POE and LDP/Warehouse. DDP is not covered (41 orders in the December 25 count). Recommendation: treat it as unknown until answered. Blocks only a future on-time measure.

**Already settled, do NOT ask again:**

- Q169 (December 30): every employee who can use Oracle may see the late-sample figures. Live and proven ([proof](https://github.com/u2giants/theoracle/issues/768#issuecomment-8236679769)).
- **How long design files take (staff answer, recorded December 30):** normally up to two working days after the Licensor's concept approval, under two conditions. The rule, its conditions and its limits: [shared business rules](https://github.com/popcre/shared-db/blob/main/docs/business-rules/product-development-workflow.md), section "Time to send the design files to the factory". Where a condition is not met or not known, do not count the case as late on this rule.
- Q79 (December 24): a late sample is a process failure; name the step that failed. See [owner rulings](https://github.com/u2giants/theoracle/blob/main/docs/owner-rulings.md).
- Q144 (December 25): what counts as the delivery date for each sales order term.
- Q145 (December 25): the factory he chose on the RFQ (request for quotation) is the sample's factory. Carry it to the sample; do not fill the Sample Vendor field.
- December 13: no staff member sees mailboxes or single emails, only Oracle's answers.
- December 22: Oracle may be taken down for a release at any time.
- AI credit running out is normal; never ask him to pay for an API.

## 1. What this application is

The Oracle is POP Creations' internal knowledge system. It reads company email, Teams chats, ClickUp tasks, meetings and order records, builds a map of how the company works, and answers staff questions with evidence. POP makes licensed home decor; a **Licensor** (the brand owner) approves each design before a factory makes a sample.

- Code: [u2giants/theoracle](https://github.com/u2giants/theoracle). The web app (Next.js) runs on Vercel at `https://oracle.designflow.app`. The "brain" (Python, folder [`apps/brain`](https://github.com/u2giants/theoracle/tree/main/apps/brain)) runs on Coolify; its health page is `https://oracle-brain.designflow.app/health`. Oracle's own data is in its own Supabase project, schema `cmap`.
- POP's **shared company database** is a different Supabase project, governed by [popcre/shared-db](https://github.com/popcre/shared-db). It holds copies of DesignFlow (the product development system), ColdLion (the ERP) and the two Google sheets below. Oracle reads it with a read-only sign-in, `oracle_directory_reader`.

## 2. What we set out to do this session, and why

Close what the December 26 handoff left: record the staff answer about design files, hand-check late samples on fresh cases, prove the nightly sheet copy over several nights, and prove the open phases of #768. The owner wants Oracle to name the step that makes samples late, and to be able to trust what it says.

## 3. Current state: what is true right now

**Done and proven**

- Staff's two-working-day rule is on main in shared-db ([#8679](https://github.com/popcre/shared-db/pull/8679), merged) and on #2197.
- The measure does **not** use that rule, because the records cannot show its conditions: of 586 samples, none links to an RFQ line and 2 have a Sample Vendor. `FILES_ALLOWED_DAYS = 4` calendar days stays as Oracle's own allowance.
- Hand check: 9 of 10 fresh cases named the right step (8 needed). In 3 of 10 the files date was too early; that defect is [#3002](https://github.com/u2giants/theoracle/issues/3002).
- Nightly sheet copy: both sheets applied on all four nights of December 27 to 30, between 2:44 and 3:49 AM EST. [popdam3 #2497](https://github.com/u2giants/popdam3/issues/2497) is closed.
- #768 Phase 6: 170 of 170 live answers since December 26, 7:06 PM EST record constitution version 1. Box ticked.

- Late-sample answers read as plain sentences, state staff's rule and its conditions ([#3001](https://github.com/u2giants/theoracle/pull/3001), [#3014](https://github.com/u2giants/theoracle/pull/3014), [#3080](https://github.com/u2giants/theoracle/pull/3080)), and are open to every employee (Q169). Decision names on screen say they are Oracle's reading, not confirmed ([#3033](https://github.com/u2giants/theoracle/pull/3033)).

**Merged on December 31, not live yet** (they ship with the first release after `0e6d64d7`)

- [#3045](https://github.com/u2giants/theoracle/pull/3045) (`96fcad5f`): a decision keeps a decider or subject only when the passage bears it out. Else the name is emptied and the decision stays.
- [#3178](https://github.com/u2giants/theoracle/pull/3178) (`8fcce807`): a repeated notice is one standing rule, not a decision a copy. How it works, who decides, and how to remove a private wording: [quirks, "Standing rules"](https://github.com/u2giants/theoracle/blob/main/docs/agents/11-intentional-quirks.md).

**Not started:** the 6 rules are not approved yet, and the old copies stand unchanged. About 9,900 decision jobs and the Licensing pilot stay closed until a blind test on unused passages is 90% right.

**Counts on December 30:** 386 batches judged, **254 late**: factory 131, design files 43, cause not known 32, Licensor approval 30, our own changes 18. On time 126, waiting for an order 6. A batch is the samples of one Licensor approved and photographed on the same days. The daily job runs at about 9:12 AM EST and writes one row per sample to `cmap.sample_delay`.

## 4. Everything we tried that did NOT work

- **A file-sent date from DesignFlow alone.** The field is empty on all 20,093 items. Emails and the Master Data date replaced it.
- **Calling every long wait before our files "design files late".** In the first count 28 of 67 such batches had waited over 30 days, because the design was waiting for an order. Those are now "cause not known".
- **A semicolon in a chat count sentence.** Oracle's answer checker splits sentences at semicolons and full stops, so half the sentence lost its proof and would be dropped. The suggestion now stands in brackets, and full stops and semicolons are removed from names. Keep it one sentence.
- **Setting the refresh for 3:40 and 6:40 AM EST.** GitHub starts this repository's schedules hours late and can merge two starts into one. That night other daily jobs started 5 to 7 hours late.
- **The shared-db permission change left the merge queue three times.** Once because newer migrations had merged first, twice because every change to the production check script edits the same fingerprint line. Fix: use row-count checks in the migration's own sidecar file, and a new version number just before merging.
- **Warning that order history updates blank Oracle's reports.** Wrong. Order history sources are not used for the map (`map_eligible` is false), so replacing them clears nothing.
- **Proving the two conditions of staff's rule from the records.** Samples link to no RFQ line, and Sample Vendor is almost always empty. Staff's rule therefore stays out of the measure.
- **Taking the first batch of an email thread as the files date.** An item added to the thread later gets a date that is too early (3 of 10 in the December 30 check). See #3002.
- **Retrying every ClickUp file that failed.** Most cannot be read: archives over 100 files, files that cannot be opened as PDF, artwork files. Only the nine stopped by the rate limit are worth it.
- **A tighter instruction for the extractor.** Paid blind test of December 31, 120 unused passages: old instruction 67% fully right, old plus the name check 77%, new instruction 66% (60% with the check). [#3003](https://github.com/u2giants/theoracle/pull/3003) is closed with the table.
- **An extra rule that a decision must state something.** It dropped nothing false and would have lost short real approvals, so it was taken out of #3045.
- **Calling a text a notice after 6 names.** Replaced by approved wordings: 20 conversations and 12 speakers only propose one. A customs notice first counted as the seventh rule stands in only 4 conversations.
- **Expecting the lost-name repair to fix decision records.** A free, unblinded look at 25 random newer Licensing records found about 16 right; 19 of 50 were right before, and 45 of 50 are needed. The instruction itself had never been tightened.

## 5. Root causes and key findings

- Most lateness with a known cause is the factory taking longer than the stage list allows. For Plain Canvas the plan says 6 days; three of four batches needed up to 23 (December 25 count). That suggests the plan is wrong, not one factory.
- The Master Data request date matches the mailed files date: 367 samples have both, 267 on the same day, 349 within a week. That is why it may stand in, but never replace, a mailed date.
- The OrderList refresh also changes production PO dates that Oracle copies into its order records ([`order_history.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/extract/order_history.py)). That makes new versions of those records, which is normal and harmless.
- ColdLion holds the customer's cancel date (16 of 18 checked orders matched). No Oracle code calls an order late or on time.
- Both Google sheets can be opened by anyone who has the link. The refresh depends on that; closing the link breaks it.
- Half of the 45,582 stored decisions are copies of one sample notice. The 6 rules (14 wordings) hold 22,442 records in 1,843 conversations; 5 near variants hold 18 records.
- Reading a passage again deletes its records, so a rule has its own id and is quoted again from another open message.

## 6. Exact next steps

1. **The release owner releases #3045 and #3178,** then queues the 6 saved payloads, one `decisions` job per rule. This comes before any held decision job, because until then no text counts as a notice. *You'll know it worked when* `cmap.decision_record` holds 6 rows of kind `rule`, `cmap.decision_repeat` about 22,440 rows, and `/decisions?kind=rule` shows counts. Use small indexed reads.
2. **Clean-up of the old copies, only on the release owner's go.** Not built. Mark copies `superseded` with their `standing_rule_id`. First write the undo list to the private folder, then do 100 copies. Before the rest: 20 questions about decisions asked before and after with no real answer lost, and a check whether superseded records push real hits out of the search. *You'll know it worked when* both checks pass and the undo was tried on the 100.
3. **#768 Phase 4.** Draw about 200 unused records and grade them blind; ask the release owner with the amount first. *You'll know it worked when* 90% are fully right. Then save the decision records of the 200 Licensing sources to the private folder, let the release owner queue the Licensing pilot (limit 200, on a day under $12), record the grade in [the precision record](https://github.com/u2giants/theoracle/blob/main/docs/verification/context-layer-decisions-precision.md) and tick the box. Until then decisions stay out of answers.
4. **#768 Phase 5.** When [#1920](https://github.com/u2giants/theoracle/issues/1920) and [#1921](https://github.com/u2giants/theoracle/issues/1921) are both closed, grade live answers again. *You'll know it worked when* an independent grade passes the gate named in #768.
5. **Look at a decision with an unconfirmed name on the live page** (#3033), optional. *You'll know it worked when* it says the name is Oracle's reading.
6. **Nine ClickUp files** that hit the provider's rate limit: the release owner holds the list. *You'll know it worked when* each is read or has a recorded reason. The other 53 failures need no retry; what is known of them is in the December 30 comment on #768.
7. **#3002** (the files date of an item added later to an email thread) is a separate fix. *You'll know it worked when* its own done-when is met.
8. **Not started, not asked for yet:** carrying the owner's RFQ factory choice to the sample (Q145), and measuring orders against the cancel date (Q133, Q144). Do not build these without a request.

## 7. Constraints and gotchas in force

- Never push to `main`. Open a pull request, wait for every test, then merge it yourself. Never merge on red. AI reviews are advice.
- One release at a time, coordinated through #768. The release owner runs releases; ask before a drain, a deploy or a Coolify change.
- Review findings on the late-sample finder must be read against Q79 first. An automatic fix ([#2607](https://github.com/u2giants/theoracle/pull/2607)) was closed for going against it.
- The repositories are public. No names of staff, customers, factories or Licensor deals, no message text and no sheet rows in issues, logs or tests.
- On port 6543 use `SET TRANSACTION READ ONLY` or `SET LOCAL` only; a session setting leaks to other users of the connection. Never use the session pooler on port 5432.
- The refresh workflow pins one popdam3 commit. A change to the merge script does nothing until that pin is moved in shared-db.
- A person's edits in PopDAM win over the sheet. Do not "simplify" that out of the merge.
- Send staff no messages for this work.
- Only the release owner releases the brain or queues production jobs, and only they allow a change to a held file (list in section 7 of the [name repair handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-27T0027Z-edge-dev4-claude-520-name-repair.md)). `answer.py` and the answer prompts belong to their Reports chat.
- Paid batches start only under $12 of Muse spending that day, and none runs at $20 or above.
- ColdLion's key: do not raise it again (ruling of August 9, 2026).

## 8. Access and environment

- GitHub: the `gh` command, signed in as `u2giants`. Sign every post.
- Oracle's own database: the Supabase connector named `supabase-oracle`; small, indexed reads only.
- Shared company database, read only: user `ai_readonly_reader`. Its password is in the 1Password vault `vibe_coding`; use it only by reference, never print it.
- **Private notes** are in the owner's Dropbox, folder `ai/oracle-late-samples-20261226`. Of December 31: `quotes_pull_20261231.json` (all active decisions), `rule_count.py` (what the rules catch), `rule_payloads.py` (the 6 payloads), `fresh_test.py`, `grade_instructions.md` and the blind sheets. Older: the first 20 hand-checked cases and the 10 of December 30, the milestone annex for Q133, `decision_sample.json` and `decision_grade_b.json` (the failed grade), `freeze.py`, `frozen_test.py` and the frozen passages, and `recount.py`, which counts late samples again without writing or using a model. They hold names, so never copy them to GitHub.
- The copies of both sheets from before the first refresh are in Dropbox, `ai/google-sheet-copies-before-first-refresh-20261225.jsonl.gz`.
- Database tests run in the pull request's checks, or on this computer against a throwaway Postgres 16 with pgvector inside Ubuntu (WSL): start one on a free port and set `DATABASE_URL` and `PGTZ=UTC`. Tests that need the graph store run only in the checks. Port 55432 belongs to another chat.

## 9. Open questions and risks

- 48 to 49 samples are not judged, mostly for lack of a Product Type on the stage list. They are left out of every count.
- The factory is known only when a production PO or a mailed name links it, so counts by factory are lower than the real number.
- If the OrderList or Master Data tabs or headers change, the refresh stops with an error. An issue is raised after 26 hours without a finished run, or after two failures in a row. With starts drifting by hours, a false 26-hour alarm is possible (December 26).
- Decision, December 25: suggested stage times are shown as suggestions only; Oracle changes no stage list.
