---
summary: "Oracle coordinator 6 closed its 12 side sessions. This file lists what landed and the 13 open tasks (task 13 is a session card nobody has started), each with its next action and proof, for a new coordinator that starts one session per task."
kind: handoff
status: OPEN
read-when: "Starting as Oracle coordinator, or looking for who carries on a task of the sessions closed on December 26, 2026."
issue: 520
owner: docs/close-nested-coordinator-6 (Oracle coordinator 6; the next coordinator takes it over)
---

# Oracle coordinator 6: the open work of 12 closed sessions

Written December 26, 2026, about 8:05 PM EST, on edge-dev4, by the chat "Oracle clear github issues". Albert asked it to close the whole session tree. The next session is a **coordinator**: it does no task work itself and starts one session per task in section 6.

Most tasks have their own handoff file with the full detail. This file gives the order, the rules between tasks and what no other file holds. It is finished when every task in section 6 is done, or lives in a newer open handoff.

## 0. Business decisions only the owner can make

They are all on [Questions for Albert](https://claude.ai/artifact/HPPhzjVmFJRi5qUxeakGkW). None of the four below was answered at 7:27 PM EST on December 26. **Read the page first. Never ask one of these a second time in chat.** No task is fully blocked by them.

**A wrong guess is recoverable; the present setting stays until he answers:**

- **Q169, who may ask Oracle why samples come late?** Now admins only. Recommendation A: every employee. Blocks step 1 of task 10.
- **Q170, raise the daily stop for reading messages from $36 to $70?** Recommendation A: yes. Until then new messages can wait until midnight. The figures of task 6 help him decide.
- **Q168, Savant as the backup that checks answers when the normal model is out.** Recommendation A. Asked by the release owner, who carries it out.
- **Q166, a separate key for tests with a $10 daily limit?** Recommendation A. Create no key before his yes.

**Not asked yet. Put each on the page only when its task reaches it, and first check that it is not there already:**

- **Missing kinds of relationships (E3 in task 7):** read the process documents again for about $25 (estimate)? Recommendation: yes, only those.
- **One figure for a daily spending limit (H5 in task 7).** Recommendation: wait for one to two weeks of recorded cost, so not before January.
- **The next month of older mail (task 4).** He first gets the true cost and gain of the first month. Recommendation follows from that.
- **DDP orders: which day counts as the delivery date?** Q144 covers FOB, mDDP, POE and LDP/Warehouse only. Recommendation: unknown until answered. Blocks only a later on-time measure.

**Not part of this work, but it touches Oracle:** Q153 and Q165 (sign-in and hosting accounts) belong to the chat "DevOps audit repairs coordinator".

**Already settled, do not ask again:** everything in [owner-rulings.md](https://github.com/u2giants/theoracle/blob/main/docs/owner-rulings.md). This work met these most: Q60, Q61, Q65, Q66, Q68, Q79, Q88, Q109, Q111, Q113, Q115, Q126, Q133, Q135, Q143 to Q145, Q151, Q155, Q157 and #1363. Also: staff review comes last; Oracle may be down for a release at any time; running out of direct AI credit is normal.

## 1. What this application is

Oracle is the private company brain of POP Creations, which makes licensed home decor. It reads company email, Teams, ClickUp, meetings and order records, builds a map of how the company works, and answers staff questions with quoted evidence. The repository [u2giants/theoracle](https://github.com/u2giants/theoracle) is **public**.

- **Web:** [apps/web](https://github.com/u2giants/theoracle/tree/main/apps/web), on Vercel, https://oracle.designflow.app. A merge puts it live.
- **Brain:** [apps/brain](https://github.com/u2giants/theoracle/tree/main/apps/brain), Python, on Coolify, [health page](https://oracle-brain.designflow.app/health). A merge only builds an image.
- **Database:** Oracle's own Supabase project, schema `cmap`. POP's shared company database is another project, governed by [popcre/shared-db](https://github.com/popcre/shared-db).
- **Release owner:** the chat "Company brain architecture review" (`local_2bf55cfc-a6d1-4fb9-a53e-dedb7fe9e90e` on edge-dev4). It alone releases the brain and queues production jobs. It is **not** closed. It has two sessions of its own, for [#1920](https://github.com/u2giants/theoracle/issues/1920) (search timeouts) and [#1921](https://github.com/u2giants/theoracle/issues/1921) (blank reports). Leave those two issues to them.
- **Muse:** Muse Ember, the cheap model that reads messages and links names. Its daily stop is $36 and resets at midnight EST. Old work pauses at $20.
- **The fixer:** an automatic job that repairs findings of the AI reviews and merges them (code in [popcre/ai-devops](https://github.com/popcre/ai-devops)).

## 2. What we set out to do, and why

Albert's words: "pull the latest repo and spin up nested subsessions to resolve each of the open Github Issues that are not being worked on". Sessions did that from December 24 to 26. The first ones were closed on the way. This file covers the 12 that were left when he asked to close everything.

## 3. Current state

**Live when this was written** (updated December 27: a later release may be out, ask the release owner): brain version [4fab5e7c](https://github.com/u2giants/theoracle/commit/4fab5e7c8a7d89d793f591f8203c75b382f33910), since December 26, 7:05 PM EST.

**Merged, waiting for the next brain release** (planned for the night of December 26): [#2848](https://github.com/u2giants/theoracle/pull/2848) (name matching pauses at $20), [#2849](https://github.com/u2giants/theoracle/pull/2849) (smaller name join), [#2794](https://github.com/u2giants/theoracle/pull/2794) (short numbers), [#2847](https://github.com/u2giants/theoracle/pull/2847) (a quote carries its writer's name), [#2855](https://github.com/u2giants/theoracle/pull/2855) (step-loop limit) and the speed changes #2808 to #2843. The release owner read those by hand. [#2830](https://github.com/u2giants/theoracle/pull/2830) (locks around the private and password steps) was read a second time and is safe.

**Open pull requests of this work** (updated December 27, 11 AM EST: only #2795 and the nine fixer changes are still open):

| Pull request | What | Task |
| --- | --- | --- |
| [#2851](https://github.com/u2giants/theoracle/pull/2851) | **Merged December 26** (needed [#2881](https://github.com/u2giants/theoracle/pull/2881) too). Conditions and limits stay in answers (the sea-days question) | 1 |
| [#2853](https://github.com/u2giants/theoracle/pull/2853) | **Merged December 26.** Private talk: whole private conversations, freelancers, and a safe repeat of a cut | 2 |
| [#2858](https://github.com/u2giants/theoracle/pull/2858) | **Merged December 26.** Takes back #2809, which would hide business emails again | 3 |
| [#2866](https://github.com/u2giants/theoracle/pull/2866) | **Merged December 26.** A rule printed under many emails is stored once | 9 |
| [#2795](https://github.com/u2giants/theoracle/pull/2795) | Clean-up of short numbers; green, **held on purpose** | 8 |
| nine branches `review-fix/…` | Held by the fixer because they touch ruling code | 11 |

**Queued batches stand still.** The release owner starts none of them until a new session says that it watches the result. Ordinary collection goes on.

### Tree closed

All ran on edge-dev4. No session holds a claim or lock in the shared database.

| Session | Id | Final state |
| --- | --- | --- |
| Answer and report fixes | `local_dc81648c-e3d8-4ba5-9c2a-45326955178b` | closed; #2851 merged |
| Issues waiting on people | `local_762f4f4f-b8c1-4b42-b929-c32525db0a90` | closed; #2853 merged; keep the branch `claude/private-whole-520`, its handoff links to a file on it |
| Mail collection fixes | `local_e9cb5c40-9cf4-45ed-b880-c9ca862d97b7` | closed; all landed |
| Message file fixes | `local_26dbf294-1b79-4495-aa6e-99f62216ecf7` | closed; all landed |
| ClickUp fixes | `local_6b11c255-9508-4a08-a782-caef9f41812a` | closed; all landed |
| AI provider fixes | `local_1a0832c5-5410-4cc8-89fe-90eb2c39d5f6` | closed; all landed |
| Repair program | `local_b82d80b4-f14b-4925-84d9-a586ed8a6c6f` | closed; all landed |
| Worker and matching fixes | `local_04f970aa-c34f-433b-a42c-d534bfc7f28d` | closed; branch `claude/short-number-cleanup` held (#2795) |
| Recommendations and quality check | `local_a766da39-9f22-4ea4-8040-3827bb674452` | closed; branch `claude/520-one-step-per-rule` open (#2866) |
| Company brain program | `local_b723df7d-0faa-45d8-ace2-3323683b7d0e` | closed; all landed |
| Automatic fixer and owner rulings | `local_7108b375-98bf-4c2a-85b8-619a55ac27a8` | finished; nothing of its own open |
| DesignFlow's exposed passwords (Q143) | `local_07c13733-193d-4012-ad26-3e99dfc1ad40` | finished; no open task |

### Landed (checked on GitHub as merged)

- theoracle: #2855, #2849, #2848, #2847, #2794, #2787, #2777, #2772, #2765, #2755, #2746, #2710, #2686, #2639, #2637, #2621, #2600, #2599, #2548, #2546 and #2531 ([all merged pull requests](https://github.com/u2giants/theoracle/pulls?q=is%3Apr+is%3Amerged)). #2621 and #2639 were not seen working in production yet (task 3).
- shared-db: [#8576](https://github.com/popcre/shared-db/pull/8576), [#8490](https://github.com/popcre/shared-db/pull/8490), [#8467](https://github.com/popcre/shared-db/pull/8467), [#8439](https://github.com/popcre/shared-db/pull/8439), [#8437](https://github.com/popcre/shared-db/pull/8437). popdam3: [#2498](https://github.com/u2giants/popdam3/pull/2498).
- ai-devops: [#4091](https://github.com/popcre/ai-devops/pull/4091), [#4096](https://github.com/popcre/ai-devops/pull/4096). designflow-backend: [#1376](https://github.com/popcre/designflow-backend/pull/1376), [#1377](https://github.com/popcre/designflow-backend/pull/1377), [#1378](https://github.com/popcre/designflow-backend/pull/1378).

## 4. What did not work

- **Letting several sessions start paid work at will.** On December 26 the $36 stop was reached at 12:54 PM EST, and new messages waited until midnight. $19.43 of it was matching of old names. Hence the $12 and $20 rules in section 7.
- **Running model tests on Oracle's own key.** Tests from several chats cost about $16 on December 25 and hid the real cost of a day.
- **Trusting a check because its test set was clean.** 218 hand-read files showed no miss. That still allows about 3 in 100, and says little about very long files. Those needed their own search.
- **Reporting a count too early.** The lost numbers were first given as 64 emails; quoted messages made it up to 399 more. Two sessions had to take back replies. Report a number only after it was counted a second way.
- **Assuming that the fixer respects earlier work.** #2809 undid #2357, and #2816 removed a needed limit. Both passed every test. The hold for owner rulings does not catch such cases, because no ruling was involved (task 11).
- **A long pause without a wake-up.** The pause for a folder move at 2:14 AM EST on December 26 was planned for one hour and lasted until 7:01 PM EST, because nobody sent the message that it was over.

## 5. Root causes and key findings

- Most waiting work competes for the same two things: the day's Muse money and the release owner's attention. The order in section 6 matters more than the number of sessions.
- Private content left safely in this order: refuse new content, close what is found, count, read by hand, then cut. Steps could be undone only because the old text was saved first.
- The technical causes of each task are in section 5 of its own handoff.

## 6. Open tasks

**First actions of the coordinator, before any task:**

1. Send the release owner your session id and the list of sessions you start. Ask which version is live and which rows of the table in section 3 are merged. *Done when* it answers.
2. Read the questions page for answers to Q166, Q168, Q169 and Q170. *Done when* each answer is passed to its task and recorded in the rulings file.
3. A question to a staff member in the Teams group with Albert is open: reference Q-PSN7, about the usual number of days for a sample step. Albert asked for it (Q88). Read the replies with the Teams connector's `get_replies`. If there is none, start its wait again. When answered: give the number to task 10, record it in the business-rule library of shared-db and on [#2197](https://github.com/u2giants/theoracle/issues/2197), and tell Albert. *Done when* the number is recorded.

**One paid batch at a time.** Tasks 2, 4, 5, 6 and 9 each hold a batch of old work that needs the release owner's go. Proposed order: lost numbers (2), ClickUp batch (5), older mail parked and then read (4), second process trial (9), held decisions (6). The release owner may change it.

**Dependencies:** all tasks can start at once; single steps wait where it says "after". Tasks 7 and 8 both touch name matching: only task 8 may ask for `resolve.py`. Tasks 2 and 3 both need #2858 live.

### Task 1. Answers keep their conditions and name the right speaker (#2764, #1990)

- **State:** #2847 is merged. #2851 is merged. The fixer then undid its core in [#2879](https://github.com/u2giants/theoracle/pull/2879), and [#2881](https://github.com/u2giants/theoracle/pull/2881) put it back; all are merged. In tests the sea-days question gave its 35 days in 2 of 3 tries, before the fix in 0 of 4.
- **Next action:** see that a release holds #2851 **and** #2881. Then the release owner asks the sea-days question three times on the live system.
- **Full brief:** [handoff, section 6](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-27T0058Z-edge-dev4-claude-answer-checks-and-quoted-writers.md), steps 1 to 10.
- **Done when:** sea-days gives "about 35 days" each time and "add 7 days" never stands without its condition; the counts of the first 20 live answers are on #520; [#2764](https://github.com/u2giants/theoracle/issues/2764) and [#1990](https://github.com/u2giants/theoracle/issues/1990) are closed.
- **Resume:** `claude/remove-passage-fill` for [#2042](https://github.com/u2giants/theoracle/pull/2042), else fresh from main.

### Task 2. Private talk stays out, lost numbers come back, old copies go (#520)

- **Grouped** because all three change the same stored conversations and share one set of saved texts.
- **State:** the check on new messages is live. #2853 is merged, not yet confirmed live. Nothing stored has been cut. 5 of 40 safe old copies are withdrawn; 35 are left, then 492 to be checked. Of 399 emails with lost numbers, 243 can come back.
- **Next action:** see that #2853 is live. Then ask for the count `recount-4`, on a version with #2858.
- **Full brief:** [handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-27T0032Z-edge-dev4-claude-520-private-talk-and-lost-numbers.md), section 6, steps 1 to 8, and the conditions in section 7.
- **The coordinator gives the written go for the cut,** after the counts and the hand check, and only when both show no lost business text. No cut before #2853 is live. $130 in all, about $15 a day.
- **Also:** a password inside a sentence far from any sign-in word is not caught ([#2782](https://github.com/u2giants/theoracle/issues/2782), about $1 to $5 a week, an estimate). Propose a way there; build nothing before the release owner agrees.
- **Done when:** each number is checked back; all 35 copies are withdrawn or written down as kept, and the 492 are checked; a sample read by hand after the cut holds no private line, and map, reports and answers are clean.
- **Resume:** fresh from main.

### Task 3. Hidden emails come back (#2271), and a right rule for link addresses (#2395)

- **Grouped** because the rule for links decides which emails are hidden.
- **State:** 48 emails are back, 688 are left: 48 prepared as step 2, then 180 and 460.
- **Next action:** when #2858 is live, check the 48 of step 2 again and have them queued. Read 20 by hand.
- **Full brief:** [handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-27T0032Z-edge-dev4-claude-2271-hidden-mail-restore.md), conditions in its section 7. $10 AI stop, about $1.27 used.
- **Then [#2395](https://github.com/u2giants/theoracle/issues/2395):** links that differ only per recipient (tracking, unsubscribe) count as the same; different invoice or payment links do not. Count first how many emails in several mailboxes the new rule would hide.
- **After #1921:** the 50 report emails.
- **Done when:** each of the 688 is restored or written down as closed; #2621 and #2639 were seen working; the link rule is live with its count on the issue.
- **Resume:** fresh from main.

### Task 4. Files in emails and Teams (#2047, #2586)

- **State:** the private check for files (version 7) is live and passed its hand test. No file of the older mail was opened yet.
- **Next action:** after midnight EST on December 27, have the older mail of October 24 to November 23 (Q151) marked and parked. Expect 2,000 to 2,400. Then batches of 25.
- **Full brief:** [handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-27T0030Z-edge-dev4-claude-2047-message-files.md).
- **Limits:** $25 or 7,000 passages in all. Then Albert gets the true cost and gain before any further month.
- **The 657 missed emails** of November 24 and the first 55 minutes of November 25 lie outside Q151. The coordinator decides after the first 100 older emails. Recommendation: yes, because a fault skipped them.
- **The 1,782 refused files:** the switch `hide_refused_files` was still off. The normal test questions run before and after, with no drop that these files do not explain.
- **Monthly workbooks ([#2586](https://github.com/u2giants/theoracle/issues/2586)):** whole sheets only, and the first 5 open only on the coordinator's word, after the hand reading.
- **Done when:** [#2047](https://github.com/u2giants/theoracle/issues/2047) and #2586 are closed with counts, cost and gain.
- **Resume:** fresh from main.

### Task 5. Older ClickUp tasks (#2555)

- **State:** about 7,900 older tasks were never collected. The batch of 1,850 had not started at 7:30 PM EST on December 26.
- **Next action:** ask the release owner for a slot after midnight EST, run one batch, compare 20 tasks with ClickUp, repeat. Then their files, then the small repair in `intake/collect.py` (a held file: agree it with the release owner).
- **Full brief:** [handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-27T0029Z-edge-dev4-claude-clickup-old-tasks-2555.md).
- **Done when:** a batch finds no new task, a new task's PDF arrives by itself, one live answer cites a task of this group, and [#2555](https://github.com/u2giants/theoracle/issues/2555) is closed.
- **Resume:** fresh from main.

### Task 6. AI spending and the held jobs (#520), then the exception report (#1708)

- **State:** the $20 pause for name matching is merged, not live. 9,272 decisions and 76 first readings are held. 4,143 present ones go first.
- **Next action:** the morning after #2848 is live, look whether name matching got a turn after midnight.
- **Full brief:** [handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-27T0030Z-edge-dev4-claude-ai-spending-and-held-jobs.md), tasks A to E.
- **On December 29** measure Monday December 28, a normal day, and compare our own record with the provider's bill. On December 25, $69.57 was recorded and $91.29 charged. Add the result to Q170.
- **The go for the held jobs** is given for file check version 7 only. It ends at a newer version or at one private find. 633 stay held.
- **After** decision records reach 45 of 50 (task 10): [#1708](https://github.com/u2giants/theoracle/issues/1708).
- **Done when:** the pause and the normal day are reported, the held jobs are read with their hand checks, and #1708 is closed.
- **Resume:** fresh from main.

### Task 7. Double names and misplaced first names (#520, row G3), and the waiting rows

- **State:** built. No join has ever run live. #2849 must be live first.
- **Next action:** prepare the first five pairs, then join, undo, compare, join again.
- **Full brief:** [handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-27T0027Z-edge-dev4-claude-520-name-repair.md), section 6.
- **Also here:** E3 and H5 (section 0), the first 10 new calls read for private talk, and [#2852](https://github.com/u2giants/theoracle/issues/2852) (clear nothing before every reader of those lists is checked).
- **Done when:** a new count shows only names left out on purpose, no count job holds names, and row G3 is done in the plan.
- **Resume:** fresh from main.

### Task 8. Name linking after the release (#768, #2857, #2771)

- **State:** #2794 and #2855 are merged, not live. #2795 is green and held.
- **Next action:** after the release read the first contradictions job: about 1,550 long loops only counted, and no jump in new findings. If not, tell the release owner at once.
- **Full brief:** [handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-27T0052Z-edge-dev4-claude-768-name-linking-cleanup.md).
- **Then:** the shortlist check on large kinds; the counting step of #2795, with 20 facts read by the release owner; [#2857](https://github.com/u2giants/theoracle/issues/2857) (wrong order links behind the loops); [#2771](https://github.com/u2giants/theoracle/issues/2771) (the scan holds everything in memory), which had no owner.
- **Done when:** the numbers are on #768, #2795 is run or closed, and #2857 and #2771 are closed.
- **Resume:** `claude/short-number-cleanup` for #2795, else fresh from main.

### Task 9. Process steps from documents (#520), and recommendations from withdrawn documents (#2263)

- **State:** the first trial of 40 did not pass: 35 right, 1 wrong, 4 lost. The fix is #2866. Job 764eb995 is held on purpose. Do not delete it: it also stops the automatic sweep.
- **Next action:** when #2866 is live, write a fixed draw of 40 new documents on #520 **before** the run, and count the 5 failed ones separately. Read all 40 in full. Record the cost.
- **Full brief:** [handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-27T0045Z-edge-dev4-claude-520-process-reading.md).
- **Then:** join the 946 repeated steps (20 read first, undo tried); take out the 4 wrong steps; read the 8,058 documents ($30 in all, about $2.25 spent); finish [#2263](https://github.com/u2giants/theoracle/issues/2263).
- **Done when:** the trial has at most 2 wrong or lost in 20, no step is stored twice, a run reports no document left, and the new counts are on #2263.
- **Resume:** `claude/520-one-step-per-rule` for #2866, else fresh from main.

### Task 10. Late samples (#2197), the nightly sheet copy, and the proofs of #768

- **State:** live. 254 of 430 batches were late on December 26, most often at the factory. The chat answer was never asked a real question.
- **Next action:** look whether the sheet copy of the night of December 26 finished before about 8 AM EST, then close [popdam3 #2497](https://github.com/u2giants/popdam3/issues/2497).
- **Full brief:** [handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-27T0029Z-edge-dev4-claude-late-samples-and-768-leftovers.md), section 6.
- **After** Q169: set who may ask, and record the ruling. **After** #1920 and #1921: grade the answers again.
- **Done when:** [#2197](https://github.com/u2giants/theoracle/issues/2197) and popdam3 #2497 are closed, and the open boxes of [#768](https://github.com/u2giants/theoracle/issues/768) for phases 4, 5 and 6 are proven.
- **Resume:** fresh from main.

### Task 11. What the automatic fixer left, and what it changed

- **State:** the fixer now refuses findings that go against a ruling (4 seen live) and holds changes to ruling code. Nine of the ten changes it held still wait open; #2813 was closed since.
- **Next action:** check the nine against [owner-rulings.md](https://github.com/u2giants/theoracle/blob/main/docs/owner-rulings.md), then merge on green or close with the reason: [#2822](https://github.com/u2giants/theoracle/pull/2822), [#2821](https://github.com/u2giants/theoracle/pull/2821), [#2818](https://github.com/u2giants/theoracle/pull/2818), [#2815](https://github.com/u2giants/theoracle/pull/2815), [#2814](https://github.com/u2giants/theoracle/pull/2814), [#2788](https://github.com/u2giants/theoracle/pull/2788), [#2786](https://github.com/u2giants/theoracle/pull/2786), [#2711](https://github.com/u2giants/theoracle/pull/2711), [#2694](https://github.com/u2giants/theoracle/pull/2694).
- **Then** the three refused findings: [#2347](https://github.com/u2giants/theoracle/issues/2347), [#2387](https://github.com/u2giants/theoracle/issues/2387), [#2373](https://github.com/u2giants/theoracle/issues/2373). The refusals of #2387 and #2373 look overcautious: they treat how capitalised words are counted as a ruling. #2387 also holds findings that were left alone.
- **Then** read the fixer's own merged changes since December 25 for one question: did it take back something an earlier change did on purpose? #2809, #2816 and #2879 did. Give the count to the session of task 13, which builds the guard; do not build it here. The release owner already read #2808 to #2843.
- **Done when:** none of the nine and three is open, and the count is with task 13.
- **Resume:** each pull request's own branch. Ask the session that holds a file before changing it.

### Task 12. Small leftovers (#2016)

- [#2016](https://github.com/u2giants/theoracle/issues/2016): the table `cmap.interview_send_flood_backup_20261110` stays until step 11 of the interview plan (Q61, #518). The scratch container `s6pg` on edge-dev3: look what it holds, and remove it only if it is the test database.
- **Library alerts:** GitHub lists 42 (1 critical, 26 high). The critical one and two high ones are `cross-spawn`: command injection **on Windows only**, so they concern the computers where we work, not the live site on Vercel. The list also holds `brace-expansion`, `transformers` (only in the Colab training file), `js-yaml`, `postcss`, `domutils`, `nanoid` and `zod`. Update `cross-spawn` to 7.1.1 first, then all that have a fix.
- Upload one harmless file on the live site: never tried since the library upgrade. Load the relation quality page once: never opened since its repair.
- **Next action:** `cross-spawn`, then the live upload and the page.
- **Done when:** each item is ticked or answered on #2016.
- **Resume:** fresh from main.

### Task 13. The fixer may not undo a repair's own tests (waiting card)

- **Where it comes from:** the only session card of this tree that nobody has started: "Hold automatic fixes that change a repair's own tests", offered by the fixer session on December 26, 9:08 PM EST. **Before starting it, check that no session with that title exists** (Albert may have clicked the card). If one runs, only follow its result.
- **Repository:** [popcre/ai-devops](https://github.com/popcre/ai-devops), not Oracle. Find the installed copy with `ai-devops root`, and work only in your own worktree of that repository.
- **Goal:** the automatic review fixer must not merge by itself a fix that changes or weakens an existing test of the pull request it corrects. Such a fix is held and the finding stays open for a session.
- **State:** not started. [#4052](https://github.com/popcre/ai-devops/issues/4052) (closed; [#4091](https://github.com/popcre/ai-devops/pull/4091) and [#4096](https://github.com/popcre/ai-devops/pull/4096)) taught the fixer to respect owner rulings. It does not cover a repair that was measured and tested but is named in no ruling.
- **Next action:** read the two reported cases first; the report was not checked independently. [#2809](https://github.com/u2giants/theoracle/pull/2809) undid #2357 (taken back by [#2858](https://github.com/u2giants/theoracle/pull/2858)), and [#2879](https://github.com/u2giants/theoracle/pull/2879) undid the core of #2851 (put back by [#2881](https://github.com/u2giants/theoracle/pull/2881)). Decide from them how to tell a changed or removed test from a new one: adding tests must not cause a hold.
- **Then** measure how many fixes merged in the last weeks in theoracle, ai-devops and shared-db the rule would have held. Keep it narrow if it catches ordinary fixes.
- **Then build:** extend the existing `ruling_hold` in [review-fixer.sh](https://github.com/popcre/ai-devops/blob/main/tools/ci/review-fixer.sh) and [review-fixer-state.py](https://github.com/popcre/ai-devops/blob/main/tools/ci/review-fixer-state.py), with tests in [test-review-fixer.sh](https://github.com/popcre/ai-devops/blob/main/tests/test-review-fixer.sh) and [test_review_fixer_state.py](https://github.com/popcre/ai-devops/blob/main/tests/test_review_fixer_state.py). No new service or second mechanism. The prompt must also tell the fixer to weigh measurements stated in the source pull request.
- **Limits:** the fixer keeps working for every other finding. Merging to main there makes the change live.
- **Done when:** both cases are shown held, ordinary fixes still go through, all tests are green, the change is merged and installed, and the result is on the issue that owns it. No open issue was found for it on December 27: search once more, then open one in ai-devops.
- **Resume:** fresh from main of ai-devops. It can start at once.

**Session cards, checked December 27.** All chats of this tree were searched. Task 13 is the only card still waiting. Four other suggestions were never shown to Albert; none is lost: the pre-pack quantities are fixed ([#2489](https://github.com/u2giants/theoracle/issues/2489), closed), the nightly sheet copy is in task 10, the library alerts are in task 12, and the brain tests already run in three shares. Cards from other projects' chats belong to those chats and are not in this file.

**Not tasks now, and why.** [#518](https://github.com/u2giants/theoracle/issues/518), [#604](https://github.com/u2giants/theoracle/issues/604), [#597](https://github.com/u2giants/theoracle/issues/597) and [#546](https://github.com/u2giants/theoracle/issues/546) wait until accuracy is complete and Albert reviews. [#474](https://github.com/u2giants/theoracle/issues/474) has its technical proof; read its last comment. [#981](https://github.com/u2giants/theoracle/issues/981) was parked by Albert ([handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-24T1918Z-edge-dev4-claude-oracle-email-sign-in-parked.md)). The architecture, maintainability, best-practice and performance issues (#2101 to #2110, #2264 to #2307, #2643 to #2672) have their own coordinator handoffs in [HANDOFF.d](https://github.com/u2giants/theoracle/tree/main/HANDOFF.d). Other open "Review finding" issues belong to the fixer.

## 7. Constraints and gotchas in force

- **Only the release owner** releases the brain, queues production jobs and allows a change to a held file (list in section 7 of the task 7 handoff).
- **Money:** a batch of old mail, files or tasks starts only when that day's Muse spending is under $12, and none runs at $20 or above. Nobody raises a limit but Albert. No model test on Oracle's key without asking the release owner.
- **Private content:** one private find stops the batch and closes it again. Nothing is deleted on a model's mark alone. Save the old text first.
- Merge only when every test is green. AI reviews and the fixer are advice. Never push to `main`. shared-db has a merge queue.
- The repository is public: no names of staff, customers or factories, no message text, and no ids together with the reason why they are private.
- **Staff:** write only in the shared Teams group with that person and Albert, never privately. A handoff gives no permission to send. Oracle's own interviews stay off.
- ColdLion's key: do not raise it again (ruling of August 9, 2026).
- Live database reads: small, indexed, read-only, through the Supabase connector. Never port 5432.
- Never design a wait or hold longer than 30 minutes. A pause needs somebody who ends it.

## 8. Access and environment

- GitHub through `gh` as `u2giants`. Oracle's database through the connector `supabase-oracle`. Teams through the connector `teams`. Credentials only in the 1Password vault `vibe_coding`; no task needs a new one.
- **Private files** are in Albert's Dropbox, folder `ai/oracle-private`. Its folder `2026-12-27-coordinator-handoff` holds the release owner's full list of conditions (`release-chat-open-conditions-dec26-evening.md`), the first five name pairs (`520-g3-first-join.md`), the ledger of earlier closed sessions and undo files. `2026-12-27-private-talk-handoff` and `2271-restore` belong to tasks 2 and 3, `ai/oracle-issue-2047-private` to task 4, `ai/oracle-late-samples-20261226` to task 10. Never copy them to GitHub.
- The release owner's chat is on edge-dev4. Start the coordinator there, so that it can message it.

## 9. Open questions and risks

- The night's release was not done when this was written. If it was taken back, every "after the release" step waits.
- On December 25, about $5 of the provider's bill could not be explained (task 6).
- 7 of 13 department reports were blank on December 26, and 303 of 345 topic reports rest on withdrawn emails (#1921, with the release owner). Answers are thinner until that is repaired.
- Decision, December 26: the 12 sessions were closed on Albert's order, not because they were worn out. No task was dropped.
- Decision, December 26: #2809 is taken back rather than repaired in a hurry; its original finding stays open as #2395.

## Child handoffs

One per task, linked there: tasks 1 to 10 in section 6. The fixer session, the DesignFlow password session and tasks 12 and 13 have none. Do not edit those files. The session that finishes a task deletes its file.
