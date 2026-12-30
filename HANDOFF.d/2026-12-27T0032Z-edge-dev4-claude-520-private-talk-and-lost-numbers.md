---
summary: "Keeping private talk out of Oracle (Q126, Q157), putting back numbers the password step took out by mistake, and old copies of conversations: what is live, what waits, and the conditions of the first cut."
kind: handoff
status: OPEN
read-when: "Continuing the private-talk cut, the lost-numbers repair or the old conversation copies in issue 520."
issue: 520
owner: claude/private-whole-520
---

# Private talk, lost numbers and old copies (#520)

Written December 26, 2026, about 7:35 PM EST, on edge-dev4, by the chat "Issues waiting on people (#518 #604 #597 #593 #474)". Its first task, those five issues, was reported finished earlier. #518, #604, #597 and #474 are still open on GitHub; read each issue for what it waits on, not this file.

## 0. Business decisions only the owner can make

None. **Already settled, do not re-ask:**
- **Q126 (Albert, "A"):** private talk and private papers are left out of Teams chats, email and ClickUp notes, new and stored. Private lines are cut and business text stays. Payroll, personal tax, medical, personal bank, retirement and hiring papers are left out whole.
- **Q157:** what one freelancer charges is private; the project details stay.
- **Leaving a whole private conversation out** is the coordinator's reading of Q126, not new words from Albert. Write it that way.
- **Money:** $130 in all for the stored items.

## 1. What this application is

Oracle is the private Company Map of POP Creations, a licensed home-decor company. It reads company email, Teams, ClickUp and meetings and answers staff questions with quoted evidence. Code: [u2giants/theoracle](https://github.com/u2giants/theoracle), a **public** repository. This work is in the brain service, [apps/brain](https://github.com/u2giants/theoracle/tree/main/apps/brain): Python, on Coolify, data in Supabase Postgres, schema `cmap`. A merge builds an image; the release owner puts it live.

Words used below:
- **Release owner:** the chat "Company brain architecture review". It does every release and queues every production job. **Coordinator:** the chat "Oracle clear github issues". If either is closed, its successor takes the role.
- **Check job:** `check_private_messages`. Asks a model, changes nothing. **Cut job:** `cut_private_messages`. Acts on a finished check job.
- **Recount:** the lost-numbers job with `act` false. Counts only.
- **Old copy:** an open source that no conversation leads to any more. Its **cover** is the current source that holds the same messages.

## 2. What we set out to do, and why

1. Private matters must not reach answers, the Map or reports.
2. The password step had taken item and order numbers out of emails by mistake. Those numbers must come back, and real passwords must stay out.
3. Old copies can still hold private lines that were cut from the current version, so they must be covered and withdrawn, or cut.

## 3. Current state

**Live** since 7:05 PM EST December 26 (brain release 4fab5e7c, as the release owner reported): the private-talk check for new messages, the paper check, and the corrected password rule ([PR 2779](https://github.com/u2giants/theoracle/pull/2779)). That rule is frozen: a further find goes into a new issue with a real example.

**Reviewed for the next release**
- [PR 2830](https://github.com/u2giants/theoracle/pull/2830), locks and connections released before the AI calls: safe, with the one gap in section 6, step 1.
- [PR 2809](https://github.com/u2giants/theoracle/pull/2809): holds emails whose copies have a link address per recipient. The release owner is reverting it ([PR 2858](https://github.com/u2giants/theoracle/pull/2858)) and reopens [#2395](https://github.com/u2giants/theoracle/issues/2395).

**Pushed, not merged when this was written: [PR 2853](https://github.com/u2giants/theoracle/pull/2853)**, branch `claude/private-whole-520`:
- the new wording for freelancers, leave and candidates, and the question whether a whole conversation is private;
- the fix of the gap in PR 2830 (`handle_cut_private_messages`, payload `again`).

The release owner agreed to the first part and asked for the second before any cut. Reports use the same wording as messages (release owner's last decision).

**Counts**
- Test of the wording: 51 of 53 wholly private conversations left out; 9 of 205 labelled as work left out, 2 of them unfairly (72252995, 366f0584). Record: [bake-off](https://github.com/u2giants/theoracle/blob/claude/private-whole-520/evals/bakeoffs/2026-12-25-private-messages.md).
- Lost numbers: 399 counted, 243 back, 103 still removed, 11 where more would go, 42 without a matching copy. Another 52 are left of the first 64. Reading again costs at most about $8.
- Old copies: 539, of which 47 covered and 492 still to be asked. 35 covered ones are left to withdraw.
- Ask-only run over everything stored: about 59,650 conversations, about $40, 4 to 6 hours (estimate).

**Hidden by a wrong version link:** part A, 9 conversations (11 links), checked by the release owner, which said it runs it. Part B, 26 conversations (30 links), waits for an answer (section 6, step 4).

**Private files:** `Dropbox/ai/oracle-private/`. They hold ids of private mail, and some hold text: never copy them to GitHub.
- `2026-12-27-private-talk-handoff/`: the lists, plans and undo texts named below.
- `2026-12-25-numbers-back-64-rows.json`: the rows of the first 64 emails as they were, for the undo.
- `2026-12-25-old-copies-5-passages.json` and `2026-12-26-old-copies-35-full.json`: the old copies as they were.
- Undo of withdrawn copies: `private-old-copies-undo.sql`, tried out in `private-old-copies-undo-test.md`. The five already withdrawn (84da2348, 7f5bd7d8, b4b171a3, f02f8b45, 404d2706) carry no note, so this saved text is their only way back.
- Undo of the version links: inside `private-wrong-version-links.sql`.
- Test evidence: `Dropbox/ai/bake-offs/theoracle/2026-12-26-private-messages-whole.zip`.

## 4. What we tried that did not work

- **Cutting by line only.** It misses some lines exactly in the conversations that are wholly private, hence the whole-conversation question.
- **The first pay wording** marked an expense repayment as pay. Reimbursed work costs are now named as not private.
- **A separate old wording for reports**, to keep 5,713 paid answers valid. Built and taken out again: the old wording lets one person's vacation days pass (report 7cb1aaf3).
- **Trusting a test copy instead of the database.** I reported a password in a Teams chat that was already gone. Read the database first.
- **Test evidence with real sign-in values.** The first zip held some. Take them out before zipping.

## 5. Root causes and key findings

- A changed wording gives every question a new key, so everything is asked again at the full price.
- "No report goes blank while it is asked again" already holds in the code. A stored report that cannot be asked is left as it is (`_apply` in [report_check.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/report_check.py) returns "unchecked"), and a build stops before writing (`test_a_build_stops_writing_when_the_check_cannot_be_asked` in [test_communities.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/tests/test_communities.py)). I found no test for the first half. A department can still be blank because a withdrawal blanked it earlier; [PR 2856](https://github.com/u2giants/theoracle/pull/2856) is about that.
- In PR 2830 a conversation that changes twice while a cut job checks it is queued again as an ordinary read. That read does not check an old conversation, so it would stay uncut and count only as "waiting".

## 6. Exact next steps

1. **Merge [PR 2853](https://github.com/u2giants/theoracle/pull/2853)** if it is still open. First look at [#768](https://github.com/u2giants/theoracle/issues/768), and wait until every test is green. Ask the release owner to have 7cb1aaf3 rewritten first. **No cut job may run before this fix is live.** You'll know it worked when the release owner confirms that the live version contains the merge.
2. **Lost numbers.** After the AI money stop ends at midnight EST the release owner starts recount-4 (`private-lost-codes-recount-4.json`: 147 emails, 3 jobs, one at a time). It must not run on a version that contains PR 2809 without its revert. Then make the final lists from `private-lost-codes-put-back-draft.json`: at most 50 emails a job, never splitting a conversation, rows saved first, the reading price per conversation. Leave 709524ea, 765fdec1 and d275fdf5 as they are, and the 42 without a matching copy: put their reasons on #520, numbers only. The coordinator's five points: count Teams, ClickUp notes and files too; include losses up to the release; put emails back only through the corrected step, with private lines staying cut; check each number and name how many could not be fetched; show that known real passwords stay out. You'll know it worked when each number is checked back and the final counts are with the coordinator.
3. **Old copies.** The release owner starts bd1f5b00 after recount-4. Compare the facts and decisions of copy and cover before the next four: ea0c7091, 07ba6cdf, 21d7ba87, 43ac44ea. Decisions job b12be03b must finish before f713c6b1; its two links must then stand in cover 9739140d. A copy goes only when the decisions of its cover are done and compared. You'll know it worked when all 35 are withdrawn or written down as kept.
4. **Part B of the version links.** Find out why some unused versions hold more passages than the current one, and send the release owner the reason and the ones to leave out. Nothing of part B runs before that. You'll know it worked when each of the 26 is run or refused.
5. **After the release of PR 2853, read by hand** the first 20 conversations left out as "unsure" and the first 50 left out whole, before the rest goes. The job report lists them (`unsure_threads`, `whole_threads`). You'll know it worked when both are read, no business text is lost silently and the numbers are with the coordinator.
6. **The three recounts and the first check** (`private-talk-stored-run.md`, `private-recounts-ids.json`). Order: the freelancer conversations with their older versions; the 6 leave emails; Teams chats 1fb36758 and c10f6710; the 18 hidden Teams chats; the marked groups and old copies; the first 1,000; the 131 single-person payment candidates (`private-payments-to-one-person.md`); then the rest, email and Teams before ClickUp. For conversations cut by line, take the union of the marks of both counts. Check the 3 earlier misses again. You'll know it worked when the refusal rate and the price are with the coordinator.
7. **The cut,** only on the conditions in section 7. Source 85ea6972 must be clean in the first run. Then the 492 old copies the same way. You'll know it worked when a sample read by hand holds no private line and the Map, links, names, reports and answers no longer carry what was cut.
8. **Password step, two later counts:** how many messages lose a value in one day (tell the release owner above about 1 in 1,000 questions), and after a week the chat messages that are only a number. You'll know it worked when both counts are on #520.

## 7. Constraints and gotchas in force

Conditions of the cut, agreed with the coordinator and the release owner:
- No cut before the fix in PR 2853 is live, and none before the coordinator's written go, after the counts and a hand check. The release owner reads the numbers first.
- Nothing is hidden on the model's mark alone. When unsure: hide and count it, do not delete.
- Leave a conversation out whole only when all of it is private. Any business text worth keeping means a cut by line.
- Reversible, with a saved list. $130 in all. The release owner sets the daily cap and expects at most $15 a day.
- The 74 hidden conversations stay hidden until the cut. The 603 never read stay closed and are not withdrawn. The 544 marked older than another version are left alone.
- Nothing once called private comes back.

House rules: database reads only through the Supabase connector for Oracle, small and indexed; never port 5432. The release owner queues every write. No model test on Oracle's OpenRouter key without asking it; the test budget of this work ($1) is spent. Nobody raises the key limit but Albert. No message to staff. No names, quotes or values on GitHub.

## 8. Access and environment

- GitHub through `gh` as `u2giants`. Supabase for Oracle through its connector, which was read-only here.
- No credential is needed. Credentials live in the 1Password vault `vibe_coding`.
- Brain tests that need a database run only in the pull request checks.

## 9. Open questions and risks

- How the new wording changes the reports was not measured. All stored report texts are asked again after the release, so there must be money for the check first.
- Conversation 74007733 was cut in 1 of 2 runs: the model is not steady there.
- An earlier version of the evidence zip with sign-in values may still be in Dropbox's version history.
