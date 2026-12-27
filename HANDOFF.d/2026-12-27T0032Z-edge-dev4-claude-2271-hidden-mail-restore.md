---
summary: "Restoring emails that Oracle hid by mistake: 48 are back, step 2 is prepared but was never queued, and about 690 more may follow under fixed conditions."
kind: handoff
status: OPEN
read-when: "Continuing the restore of held or withdrawn emails in issue 2271."
issue: 2271
owner: docs/handoff-2271-restore
---

# Restore the emails Oracle hid by mistake (#2271)

Written December 26, 2026, about 7:32 PM EST, on edge-dev4, by the chat "Mail collection fixes (11 review findings)". All its code is merged. The eleven review findings it was started for are finished.

## 0. Business decisions only the owner can make

None. Nothing in this workstream needs the owner.

**Already settled, do not re-ask:**
- The coordinator chat ("Oracle clear github issues") cleared the emails in groups A and B for restoring on December 25, 2026, under the conditions in section 7. Everything else stays closed.
- No user may ever see mailboxes or single emails, only Oracle's answers (Albert, December 13, 2026).
- Oracle may be taken down for a release at any time (Albert, December 22, 2026).

## 1. What this application is

Oracle is the private Company Map of POP Creations, a licensed home-decor company. It reads company email, Teams, ClickUp and meetings and answers staff questions with quoted evidence. Code: [u2giants/theoracle](https://github.com/u2giants/theoracle), a **public** repository.

The part that matters here is the brain service, [apps/brain](https://github.com/u2giants/theoracle/tree/main/apps/brain): Python, on Coolify as `oracle-brain` ([health](https://oracle-brain.designflow.app/health)). A merge builds an image; the release owner puts it live. Its data is Supabase Postgres, schema `cmap`.

Words used below:
- **Held:** `cmap.intake_item.restricted_review` is true, so Oracle does not use the email.
- **Withdrawn:** `retracted_at` is set, so the email is out of its conversation.
- **Group A:** 589 emails that are held but not withdrawn. **Group B:** 1,218 that are both. **Group C:** everything else that is hidden. It stays closed.
- **Release owner:** the chat "Company brain architecture review". It queues every production job and does every release.
- **Coordinator:** the chat that starts and watches the working chats.
- **Report step:** a restore whose conversations are quoted in Oracle's topic reports. Changing such a conversation blanks and rewrites those reports.

## 2. What we set out to do, and why

On December 13, 2026 a one-time re-read of all mail compared the copies of each email in different mailboxes. Where two copies differed at all, Oracle hid the email. Nobody ever reviewed them, so ordinary business mail was missing from answers. The goal: put back the emails that are provably the same message, and keep closed whatever is doubtful.

## 3. Current state

**Done and proved**
- 48 emails of group A were restored on December 25, 2026, 2:25 PM EST (step 1). All 35 of their conversations were rebuilt and passed the private-talk check. The chat read 35 of the rebuilt emails, up to 1,500 characters each: nothing private, no wrong match. Estimated cost $1.27.
- On December 26, 2026, about 7:25 PM EST the database still shows 48 restored emails, and 0 emails with `withdrawal_reason = 'mandatory_erasure'`. That second number was a promised re-check.
- [PR 2600](https://github.com/u2giants/theoracle/pull/2600) (1,431 mailbox copies were saved again on every mail pass) is **live and works**: the sum of their `revision` stayed 705,129 while their last check moved from 7:01 to 7:27 PM EST on December 26.

**Merged, live state not proved**
- [PR 2621](https://github.com/u2giants/theoracle/pull/2621) and [PR 2639](https://github.com/u2giants/theoracle/pull/2639): a restore's rebuild jobs wait in the `intake_backfill` line, so new mail goes first. They stay in the main line when continuous collection is off. The live version is not visible from outside; ask the release owner. Step 2 is the natural proof.

**Prepared, never queued**
- Step 2: 48 emails in two conversations. It was to be queued on the morning of December 26. No restore after step 1 shows in the database.

**Not started**
- Steps 3 to 5 of A: 130 emails whose conversations were in no topic report of build 710.
- The report step of A: exactly 50 emails, touching up to about 165 of the 205 reports of build 710.
- Group B: 460 emails. Not yet checked against the reports, and not yet priced.

Main code: [held_copies.py](https://github.com/u2giants/theoracle/blob/250aa037db352401820fb2ed7d98887bcdbdbcad/apps/brain/brain/intake/held_copies.py). `release_held_copies` counts or restores, `undo_release` closes again, `MAX_RESTORE = 50`. Tests: [test_held_copies.py](https://github.com/u2giants/theoracle/blob/250aa037db352401820fb2ed7d98887bcdbdbcad/apps/brain/tests/test_held_copies.py).

**Private files.** The id lists, the rows as they were before, and the ready job payloads are in Albert's Dropbox, folder `Dropbox/ai/oracle-private/2271-restore/`. Start with `README-private.md` there. They hold ids of private mail: never copy them to GitHub.

## 4. What we tried that did not work

- **First theory: quoted history differs between mailboxes.** Wrong. A sample of 20 emails showed the only text differences are web addresses, which fits tracking links made per recipient.
- **Releasing every email that passes the comparison.** Not safe. 133 of those that passed were Outlook's own error logs, not emails. Two were in conversations closed as private papers. They were taken off the lists.
- **Trusting the comparison alone.** Searching the full texts closed 16 more emails of A and 7 of B because of the values in them. The comparison proves "same message", not "safe to use".
- **Putting rebuild jobs in the main line.** They stood ahead of new mail, hence PR 2621. That PR first ignored that nothing works the backfill line when collection is off, hence PR 2639.
- **Restoring a conversation that reports quote.** Step 1 rebuilt one conversation whose old versions fed 143 reports, and those were blanked. That is why report conversations are kept apart and go last.

## 5. Root causes and key findings

- In the sample the holds came from links that differ per recipient, not from damaged rows. Links to a different **site** still count as doubt.
- Reading cost follows the conversation, not the email: about $0.0027 for each passage in a conversation that is read in full (`cmap.source.ingest_tier = 'full'`), nearly nothing for `rag_only`. One single email in the report step has 1,132 passages and costs about $3 alone.
- `restore_undo` with `ids` accepts any live email, also one that was never restored. Always send ids from the saved file of that step.
- No attached file of the 48 restored emails had been collected on December 25, so the private-paper check had nothing to judge.
- Report builds move on. The newest build is 730; the lists were split against build 710. The split must be made again before each step.

## 6. Exact next steps

1. **Tell the release owner you watch the results.** It starts no batch of this workstream before a new chat says so. Ask whether PR 2621, PR 2639 and the revert of PR 2809 are live. **Restore nothing before that revert is live.** You'll know it worked when it answers all three.
2. **Re-check step 2 on the day.** For each of the 48 ids: still held, row equal to the saved old state, conversation not quarantined, `source_id` not in `source_ids` of any `cmap.community` row of the newest complete `graph_version`. Move any that fail to the report step. The job itself compares the mailbox copies again. You'll know it worked when all remaining ids pass.
3. **Send the step 2 payload to the release owner to queue.** It is an `intake_collect` job, mode `held_copy_release`. You'll know it worked when its report lists the ids as released and the rebuild jobs show `lane = 'intake_backfill'`.
4. **Read at least 20 of the restored emails as rebuilt,** and the lines the private-talk check cut. Check that every rebuilt source has `private_checked` set and no job failed. Any private one or wrong match: ask the release owner to run the undo payload for all 48, stop, and tell the coordinator. You'll know it worked when 20 are read and nothing is private.
5. **Prepare and run steps 3 to 5 of A** (list `no_reports_left`, 130 ids, at most 50 in a step, whole conversations together). For each step: read the start of each email, search the full text for passwords, keys, card and bank numbers, save old state, payload and undo payload in the private folder, then repeat 2 to 4. You'll know it worked when all 130 are restored or written down as closed.
6. **Run the report step of A** (list `reports_step`, 50 ids) in one step, so that reports are touched once. Only after the release owner confirms that the Blank reports check is live ([#1921](https://github.com/u2giants/theoracle/issues/1921)); with it a rebuild should no longer blank reports. You'll know it worked when no topic report stays blank after the next build.
7. **Group B** (list `B.restore`, 460 ids). First check the reports and price it. Then 50 with 20 read, then the rest in steps of at most 50. Mode `withdrawn_copy_release`. You'll know it worked when every id is restored or written down as closed.
8. **Read the three emails named in the private README** after the checks, then restore them or leave them closed for good. You'll know it worked when each has a written decision.
9. **Report once to the coordinator, write the counts on #2271 and close it.** You'll know it worked when the issue is closed with the final counts, and this file is deleted.

## 7. Constraints and gotchas in force

Conditions agreed with the coordinator on December 25, 2026:
- An email goes back only when the private-talk filter and the private-paper check are live for email and have judged it. If a check cannot answer, it stays closed.
- Search for passwords, keys, card and bank numbers first. Remove the value or keep the email closed.
- On the day itself, check again: still in a mailbox Oracle reads, same sender and text, not marked private, no link to another site, conversation not closed as private.
- Save the list and the old state first, so one job closes everything again.
- Any private one or wrong match: stop, close that step again, and tell the coordinator.
- AI cost stop: **$10 for all of A and B together.** About $1.27 is used. The rest of A is expected to cost about $6.
- One message to the coordinator, at the end or when stopped.

These stay closed: emails with another sender address, emails whose owner removed them or whose copy is gone, emails without a source, the three in the conversation without a usable mail copy, the 133 Outlook logs, and all of group C. Doubt always means closed. No email is erased.

Agreed with the release owner on December 25, 2026:
- It queues every job and picks the hour. At most 50 emails in a step, 20 read by hand in each.
- Say for each step whether its conversations sit in reports of the newest build. All that do go in one step, with the largest email last.
- No tests on Oracle's OpenRouter key without asking it. On December 25 the key hit its daily limit and search went down with it.

House rules: database reads only through the Supabase connector for Oracle, small and indexed, inside `begin read only`; never the session pooler on port 5432. No mailbox reads by loose script. Wait for all tests before a merge. The brain files `collect.py`, `worker.py`, `db.py` and `retract.py` were held by the release owner; ask before editing them.

## 8. Access and environment

- GitHub through `gh` as `u2giants`. Supabase for Oracle through its connector.
- No secret is needed for the next steps. Credentials live in the 1Password vault `vibe_coding`.
- Brain tests need Postgres and FalkorDB containers; the pull request checks run them all.

## 9. Open questions and risks

- [PR 2809](https://github.com/u2giants/theoracle/pull/2809), merged December 26, 2026, undid [PR 2357](https://github.com/u2giants/theoracle/pull/2357): copies whose links differ only by the recipient's own address counted as different again. The release owner takes it out before the next brain release. It held no email: on December 26, 7:38 PM EST the held, not withdrawn emails number 541, exactly 589 minus the 48 restored. A repair that also tells two different invoices apart is open in [#2395](https://github.com/u2giants/theoracle/issues/2395); if it lands first, run the count of A and B again before restoring.
- One review note on PR 2639 was left open on purpose: if collection is switched off while a rebuild waits in the backfill line, that rebuild waits until collection is on again. Production has collection on.
- Files attached to restored emails may be collected later. Look once whether the private-paper check judged them.
- The issue text still says 236 conversations; the real size is in section 1.
- The coordinator asked every chat to carry forward the conditions on "1,782 refused email files". This chat never handled those and holds no condition on them. They appear to belong to [#2047](https://github.com/u2giants/theoracle/issues/2047).
