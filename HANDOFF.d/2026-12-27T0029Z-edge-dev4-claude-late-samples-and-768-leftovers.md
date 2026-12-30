---
summary: "Late samples are judged daily and answered in chat (admins only until Q169); left are the owner's Q169 answer, a live chat proof, a hand check, the first overnight sheet refresh and the #768 proofs."
kind: handoff
status: OPEN
read-when: "Working on late samples (#2197), the nightly Google sheet refresh, or the unfinished live proofs of #768."
issue: 2197
owner: claude/late-samples-in-chat
---

# Late samples (#2197), the nightly sheet refresh, and what is left of #768

Written December 26, 2026, 7:29 PM EST, on `edge-dev4`, by the Claude chat "Company brain program: remaining steps (#768)". Everything this chat wrote is merged. It holds no shared-db claim (closeout check passed December 26, 7:27 PM EST). This file is finished when [#2197](https://github.com/u2giants/theoracle/issues/2197) is closed with its proof **and** the other open items in section 6 are done or live in another open handoff.

## 0. ⚠️ BUSINESS DECISIONS ONLY THE OWNER CAN MAKE

**Asked already, waiting for an answer (never ask again; read the answer on his questions page):**

- **Q169: who may see the late-sample counts in chat?** A: every employee. B: totals for everyone, factory and Licensor names for admins. C: admins only. Nothing is blocked; it stays at C until he answers. Blocks step 1.

**Not settled, a wrong guess is recoverable:**

- **How many days may we take to send our files after the Licensor's approval?** DesignFlow plans none. Oracle uses 4 days as a working assumption and says so. Check the questions page for it before asking. Recommendation: keep 4. Blocks nothing.
- **When is a sample's wait really a wait for an order?** Oracle calls the cause "not known" when our files went out more than 30 days after the approval with no customer's order in sight. Also an assumption. Recommendation: keep 30. Blocks nothing.
- **Delivery date for orders on DDP terms.** Q144 settles FOB, mDDP, POE and LDP/Warehouse. DDP is not covered (41 orders in the December 25 count). Check the questions page before asking. Recommendation: treat it as unknown until answered. Blocks only a future on-time measure.

**Already settled, do NOT ask again:**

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

1. **Late samples (#2197).** The owner wants Oracle to say which step makes samples late: factory, Licensor approval, our design files, or our own revisions, and for whom.
2. **Nightly sheet refresh ([popdam3 #2497](https://github.com/u2giants/popdam3/issues/2497)).** The Master Data and OrderList Google sheets were copied into the shared database by hand and went stale. They now refresh themselves.
3. **The unfinished live proofs of [#768](https://github.com/u2giants/theoracle/issues/768),** the company brain program.

## 3. Current state: what is true right now

**Late samples: built, merged, live.**

- The rules and the daily job are in [`late_samples.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/late_samples.py). Results are in `cmap.sample_delay`, one row per sample. The daily consultant pass runs it at about 9:12 AM EST.
- Live on December 26: 560 samples in 430 batches, **254 batches late**. Main cause: factory 133, our design files 41, Licensor approval 30, our revisions 19, not known 31. A batch is the samples of one Licensor approved and photographed on the same days.
- The date we sent files comes from DesignFlow, else a mailed date, else the Master Data sample request date ([#2548](https://github.com/u2giants/theoracle/pull/2548), live). DesignFlow's own date is blank on every item.
- The permission for that Master Data read is live ([shared-db #8437](https://github.com/popcre/shared-db/pull/8437), claim [#8503](https://github.com/popcre/shared-db/issues/8503) closed).
- **Chat answer** ([#2710](https://github.com/u2giants/theoracle/pull/2710)): merged, and in brain version [`4fab5e7c`](https://github.com/u2giants/theoracle/commit/4fab5e7c8a7d89d793f591f8203c75b382f33910), live since December 26, 7:05 PM EST. The code is the last section of [`answer/numbers.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/answer/numbers.py). One setting, `CHAT_AUDIENCE` in `late_samples.py`, is `admins`. **Not proved:** nobody has asked it a real question in chat.

**Nightly sheet refresh: built, live; the overnight timing is not proved.**

- Workflow: [`google-sheet-refresh.yml`](https://github.com/popcre/shared-db/blob/main/.github/workflows/google-sheet-refresh.yml). The merge logic is [`nightly-sheet-refresh.py`](https://github.com/u2giants/popdam3/blob/main/scripts/nightly-sheet-refresh.py) in popdam3. It writes nothing when rows or a column's filled cells fall by more than 5%.
- First unattended run, December 26 ([run 51966489603](https://github.com/popcre/shared-db/actions/runs/51966489603)): good. Master Data 16,678 rows before and after, 35 changed; OrderList 25,465 lines, no change. But it ran at 10:13 AM EST instead of 3:40 AM.
- [shared-db #8576](https://github.com/popcre/shared-db/pull/8576), merged December 26, 7:21 PM EST, starts it at 8:40 and 11:40 PM EST.

**#768: built, but three live proofs are open.** See its unticked boxes: Phase 4 (decision records: 19 of 50 correct, 45 needed), Phase 5 (answer grade, last one failed December 10), Phase 6 (one live answer record that shows its constitution version).

## 4. Everything we tried that did NOT work

- **A file-sent date from DesignFlow alone.** The field is empty on all 20,093 items. Emails and the Master Data date replaced it.
- **Calling every long wait before our files "design files late".** In the first count 28 of 67 such batches had waited over 30 days, because the design was waiting for an order. Those are now "cause not known".
- **A semicolon in a chat count sentence.** Oracle's answer checker splits sentences at semicolons and full stops, so half the sentence lost its proof and would be dropped. The suggestion now stands in brackets, and full stops and semicolons are removed from names. Keep it one sentence.
- **Setting the refresh for 3:40 and 6:40 AM EST.** GitHub starts this repository's schedules hours late and can merge two starts into one. That night other daily jobs started 5 to 7 hours late.
- **The shared-db permission change left the merge queue three times.** Once because newer migrations had merged first, twice because every change to the production check script edits the same fingerprint line. Fix: use row-count checks in the migration's own sidecar file, and a new version number just before merging.
- **Warning that order history updates blank Oracle's reports.** Wrong. Order history sources are not used for the map (`map_eligible` is false), so replacing them clears nothing.

## 5. Root causes and key findings

- Most lateness with a known cause is the factory taking longer than the stage list allows. For Plain Canvas the plan says 6 days; three of four batches needed up to 23 (December 25 count). That suggests the plan is wrong, not one factory.
- The Master Data request date matches the mailed files date: 367 samples have both, 267 on the same day, 349 within a week. That is why it may stand in, but never replace, a mailed date.
- The OrderList refresh also changes production PO dates that Oracle copies into its order records ([`order_history.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/extract/order_history.py)). That makes new versions of those records, which is normal and harmless.
- ColdLion holds the customer's cancel date (16 of 18 checked orders matched). No Oracle code calls an order late or on time.
- Both Google sheets can be opened by anyone who has the link. The refresh depends on that; closing the link breaks it.

## 6. Exact next steps

1. **When Q169 is answered:** set `CHAT_AUDIENCE` in `late_samples.py` to `everyone` (A), `totals` (B) or `admins` (C). Change the line in `tests/test_late_samples.py` that asserts `admins`, and record the ruling in `docs/owner-rulings.md`. One pull request, then the next brain release. *You'll know it worked when* the tests for all three levels pass and the setting is in the running version. For answer C nothing changes in code; only record it.
2. **Prove the chat answer live.** An admin asks Oracle in chat "Why do our samples come late?". Never sign in as a person to do it. This is one paid model call; ask the release owner first if a spending limit is in force. *You'll know it worked when* the answer states the late batch count, and it equals the admin report's count that day. Then record it on #2197.
3. **Hand check on fresh cases (last box of #2197).** Take about 10 late samples judged after December 25 that are not among the 20 already checked, and compare the named step with the mail. The 20 checked cases are in the private notes (section 8). *You'll know it worked when* at least 8 of 10 agree and the result, as counts only, is on #2197. Then close #2197 if step 2 is also done.
4. **Check the overnight refresh.** In the Actions list of popcre/shared-db, open the newest "Google Sheet Refresh" run started by the schedule after December 26, 7:21 PM EST. *You'll know it worked when* it succeeded before about 8 AM EST and both count lines say `"applied": true` with no large fall. Then tick the last box of [popdam3 #2497](https://github.com/u2giants/popdam3/issues/2497) and close it. If it is still late, move the start earlier in both the workflow and [`scheduled-workflows.json`](https://github.com/popcre/shared-db/blob/main/config/scheduled-workflows.json).
5. **#768 Phase 6:** read one new live answer record (`cmap.answer_trace`) made after version `4fab5e7c`. *You'll know it worked when* it shows constitution version 1. Tick the box.
6. **#768 Phase 4:** grade 50 new random decision records after the tighter extractor instruction. It costs money, so agree a spending window with the release owner. *You'll know it worked when* 45 of 50 are correct. Until then decisions stay out of answers.
7. **#768 Phase 5:** grade live answers again once [#1920](https://github.com/u2giants/theoracle/issues/1920) and [#1921](https://github.com/u2giants/theoracle/issues/1921) are finished. *You'll know it worked when* an independent grade passes the gate named in #768.
8. **#768, small leftover:** retry the roughly 25 ClickUp files that failed to read. *You'll know it worked when* each is read or has a recorded reason.
9. **Not started, not asked for yet:** carrying the owner's RFQ factory choice to the sample (Q145), and measuring orders against the cancel date (Q133, Q144). Do not build these without a request.

## 7. Constraints and gotchas in force

- Never push to `main`. Open a pull request, wait for every test, then merge it yourself. Never merge on red. AI reviews are advice.
- One release at a time, coordinated through #768. The release owner runs releases; ask before a drain, a deploy or a Coolify change.
- Review findings on the late-sample finder must be read against Q79 first. An automatic fix ([#2607](https://github.com/u2giants/theoracle/pull/2607)) was closed for going against it.
- The repositories are public. No names of staff, customers, factories or Licensor deals, no message text and no sheet rows in issues, logs or tests.
- On port 6543 use `SET TRANSACTION READ ONLY` or `SET LOCAL` only; a session setting leaks to other users of the connection. Never use the session pooler on port 5432.
- The refresh workflow pins one popdam3 commit. A change to the merge script does nothing until that pin is moved in shared-db.
- A person's edits in PopDAM win over the sheet. Do not "simplify" that out of the merge.
- Send staff no messages for this work.

## 8. Access and environment

- GitHub: the `gh` command, signed in as `u2giants`. Sign every post.
- Oracle's own database: the Supabase connector named `supabase-oracle`; small, indexed reads only.
- Shared company database, read only: user `ai_readonly_reader`. Its password is in the 1Password vault `vibe_coding`; use it only by reference, never print it.
- **Private notes** are in the owner's Dropbox, folder `ai/oracle-late-samples-20261226`: the 20 hand-checked cases, the milestone annex for Q133, and `recount.py`, which counts late samples again without writing or using a model. They hold names, so never copy them to GitHub.
- The copies of both sheets from before the first refresh are in Dropbox, `ai/google-sheet-copies-before-first-refresh-20261225.jsonl.gz`.
- Database tests need Postgres and run in the pull request's checks. The others run locally with `pytest --noconftest tests/test_late_samples.py`.

## 9. Open questions and risks

- 48 to 49 samples are not judged, mostly for lack of a Product Type on the stage list. They are left out of every count.
- The factory is known only when a production PO or a mailed name links it, so counts by factory are lower than the real number.
- If the OrderList or Master Data tabs or headers change, the refresh stops with an error. An issue is raised after 26 hours without a finished run, or after two failures in a row. With starts drifting by hours, a false 26-hour alarm is possible (December 26).
- Decision, December 25: suggested stage times are shown as suggestions only; Oracle changes no stage list.
