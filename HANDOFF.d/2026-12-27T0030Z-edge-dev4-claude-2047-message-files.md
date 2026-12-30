---
summary: "Files in emails and Teams: the checks are live. The files of emails from October 24 to November 23, 2026 are not read yet; the plan is agreed and waits for its first step."
kind: handoff
status: OPEN
read-when: "Working on issue 2047, reading files of older emails (Q151), private papers, refused files, or cutting pay out of monthly workbooks."
issue: 2047
owner: claude/2047-handoff
---

# Files in emails and Teams (issue 2047), December 26, 2026, edge-dev4/claude

## 0. Business decisions only the owner can make

None is waiting. Settled, do not ask again, all in [owner-rulings.md](https://github.com/u2giants/theoracle/blob/main/docs/owner-rulings.md):

- Q66: a file is read only if the message shows it helps understand the business.
- Q111: read all business reports.
- Q126: pay, health, family and one person's performance stay out.
- Q151: read the files of emails from October 24 to November 23, for at most $25.
- Q155: guides and written instructions may be read.
- Q157: everything a freelancer charges is private.

After step 4 below the owner gets the true cost and gain, before any further month is read.

## 1. What this application is

Oracle answers questions of employees of POP Creations from the company's own emails, chats, meetings and tasks. Its "brain" (Python, [apps/brain](https://github.com/u2giants/theoracle/tree/main/apps/brain)) collects them, reads the attached files, cuts them into passages and builds a map from which it answers. Paid models read the files. "Muse" is the model that does most of that reading; its daily spending stop is $36.

## 2. What we set out to do, and why

[Issue 2047](https://github.com/u2giants/theoracle/issues/2047): Oracle read files it should not (pay lists, bank papers, spam) and missed files it should read (business reports). The goal is to let in useful files only, keep private papers out, and catch up on older mail at a known price.

## 3. Current state

- **Live** since December 26, 7:05 PM EST (as the release owner reported, release 4fab5e7c): the private-paper check and the hold for very long files of the older month, [PR 2765](https://github.com/u2giants/theoracle/pull/2765), merged. All code of this session is merged and nothing is half done.
- **Checked:** a sample of 218 files, and all 115 stored files of over 600 passages: no pay found. In a control, 82 of 84 planted pay examples were found, with no false alarm in 12 untouched files. Known limit: a pay table without a heading can be missed now and then. The numbers are on the issue.
- **Not started:** the older mail (Q151). Its first step was agreed for after midnight EST, December 27. If it ran after this was written, the count in step 1 shows it.
- **Private working files** (plan, SQL, id lists) are not on GitHub on purpose. They are in the owner's Dropbox, folder `ai/oracle-issue-2047-private`, with a README. Start with `2047-q151-older-mail-plan.md` (the last sections win over the first) and `2047-q151-park-release.sql` (parts A, A2, B, C, D).

## 4. What did not work

- Showing the model only some places of a long sheet: pay deeper in it could stay unseen. Now every row with a new name beside a figure is judged.
- Refusing every long file with staff names beside amounts: that also refused sales reports, against Q111.
- Letting the file job keep the $25 by itself: it cannot. Its only limit is $5 a run, and a run comes by itself after the mail run. That is why older emails are first "parked": set aside with the scan date 2000-01-01.
- Marking exactly 30 days back: it missed 657 emails of November 24 and the first 55 minutes of November 25.
- Counting over all emails through the read-only connector: it timed out on December 26.

## 5. Root causes and key findings

- An email older than the feature has no mark that it carries files. The job must ask Microsoft for it first (`recover_days`).
- About 10% of the allowed email files have over 600 passages, and one alone can cost more than $15. Hence the hold in [held_files.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/held_files.py).
- Estimate for Q151: 2,000 to 2,400 emails with files, 240 to 450 allowed files, $20 to $70 in all. So $25 probably stops it before the end, newest first.
- Rules and their reasons: "Private papers" in [11-intentional-quirks.md](https://github.com/u2giants/theoracle/blob/main/docs/agents/11-intentional-quirks.md).

## 6. Exact next steps

The "release owner" is the session that owns brain releases and queued jobs. It runs steps 1 to 3 on the server; the holder of this handoff checks the results.

1. **Mark and park.** After midnight EST queue the `intake_collect` job `{"mode": "message_files", "recover_days": 65, "limit": 1}` (65 on December 27, one more for each later day). Run part A once while it runs and again right after it ends. You'll know it worked when part A2 gives two numbers, inside and outside Q151, and no unopened older email is left unparked.
2. **Look at the number before anything is released.** Expected inside Q151: 2,000 to 2,400. Done when the size is confirmed or the difference is explained.
3. **Read in batches.** Before each batch run part D: start only when today's Muse spending is under $12, never at $20 or above. Part B releases 25 emails; then queue `{"mode": "message_files", "limit": 25}`. After each batch run `python -m brain.intake.held_files` and part C. Read held files marked "may be pay" by hand, then pass or close them. For files too long for the map, look quickly for a second amount beside the same name, and for a name and a digit in one cell. The next batch starts only after that. After 100 emails set the size again from the real cost per email, at most 100. Done when $25 or 7,000 passages are reached, or no parked email inside Q151 is left. Extra questions about long files count toward the $25.
4. **Check and report.** Read by hand the payment pages of all new files and 20 random files. Put the number of held files, the true cost and the gain on the issue, and give them to the owner before any further month. Done when that comment is on the issue.
5. **The 657 emails of November 24 and 25** are not part of Q151. Step 1 marks and parks them too. They need their own go from the coordinator. Done when their files are read or the coordinator says no.
6. **Refused files (1,782 at the last count) leave the answers** through the switch `hide_refused_files` in `cmap.worker_setting`. It is off. Conditions: the 10 known guides were judged again under Q155 (`judge_email_files --by-hand`), and the normal test questions run before and after with no drop that these files do not explain. The release owner switches it on. Done when it is on and both test runs are on the issue.
7. **Monthly workbooks:** cut private sheets out inside the reading step. A sheet goes in only when it was judged business; pay, bank, card and unsure sheets stay out. Totals that give one or two people's pay away are cut too. Before any workbook opens: the ids, and a line-by-line reading of all sheets of two of them. The first 5 open only on the coordinator's word, after every line was searched for amounts beside employee names. Expense reports stay closed. See also [issue 2586](https://github.com/u2giants/theoracle/issues/2586). Done when the first 5 are open and read.
8. **A small, cheap daily second look** at newly refused files with a stronger allowed model (not Sonnet). Done when it runs daily and reports a count.
9. **Later, small:** joined headings such as hourlyRate, grossPay and netPay in the check; false alarms on own-account wires and customs forms; about 8,400 ClickUp pictures never read; company bank statements; cutting amounts out of freelancers' invoices so the rest can be read (Q157).
10. **Close** issue 2047 with a final cost report, and delete this file and the Dropbox folder.

## 7. Constraints and gotchas

- The issue and the repository are public: no file ids, names or amounts of people there.
- "Unsure means closed": a file that may hold pay leaves search at once and is then read by hand. Files closed or passed by hand (check version `hand`) are never judged again.
- Do not delete Oracle's stored file copies. Do not reopen files that were closed by hand.
- Queued jobs, drains and releases go through the release owner. Do not raise `BRAIN_INTAKE_MAX_USD`.
- A single file that would cost over $2 is held and listed.
- No model tests on Oracle's OpenRouter key without asking the release owner; live answers use it.
- No scans through the session connection (port 5432); only small read-only queries.
- Database tests of the brain run only on GitHub, not on this computer.

## 8. Access and environment

- Code: branch `main` of this repository; start each change in a new worktree. All tests must pass on GitHub before a merge.
- Database: Supabase, read-only through the Supabase connector. The connection is in 1Password, vault `vibe_coding`.
- Jobs on the server: only the release owner.

## 9. Open questions and risks

- The number of files on older emails is an estimate until step 1.
- A batch of 25 should keep the day under $20 of Muse, but new mail spends the same money on the same day.
- 1,844 of the older emails had no mailbox copy when counted, so their files cannot be fetched.
- This session did not verify whether the 10 guides were judged again.
