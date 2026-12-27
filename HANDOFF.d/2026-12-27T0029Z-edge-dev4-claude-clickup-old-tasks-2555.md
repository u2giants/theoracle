---
summary: "About 7,900 older ClickUp tasks still have to be collected and read, in batches under a daily spending rule, and then their files."
kind: handoff
status: OPEN
read-when: "Starting, checking or finishing the collection of older ClickUp tasks (issue 2555)."
issue: 2555
owner: claude/clickup-old-tasks-2555
---

# HANDOFF: collect the older ClickUp tasks (Dec 26, 2026, evening EST, edge-dev4/claude)

## 0. Business decisions only the owner can make

None.

Already settled, do not ask again:

- Tasks and files of the private ClickUp space may be used in answers to everyone, but never shown (Dec 24, 2026, [owner rulings](https://github.com/u2giants/theoracle/blob/main/docs/owner-rulings.md), [#2053](https://github.com/u2giants/theoracle/issues/2053)). This does not cover ClickUp Docs, or a list, task or file ClickUp refuses us.

## 1. What this application is

Oracle is POP Creations' company brain. It collects email, Teams messages, ClickUp tasks and other sources, reads them with AI models, and answers staff questions. The "brain" is a Python service in [`apps/brain`](https://github.com/u2giants/theoracle/tree/main/apps/brain), live at https://oracle-brain.designflow.app. The website is https://oracle.designflow.app. Data is in a Supabase Postgres database, schema `cmap`.

## 2. What this session set out to do, and why

The session was given eight review findings about ClickUp: #1092, #1101, #1104, #1105, #1108, #1139, #1524 and #1607. All are closed. While proving them, it found that about 9,200 older ClickUp tasks were never collected ([#2555](https://github.com/u2giants/theoracle/issues/2555)). The one full run, on December 2, stopped at the first short page of ClickUp's list. Answers about 2018 to 2023 therefore miss them.

## 3. Current state

**Done and live**

- The cause is fixed, and a run can be limited to a number of new tasks: [#2560](https://github.com/u2giants/theoracle/pull/2560), [#2577](https://github.com/u2giants/theoracle/pull/2577).
- Batch 1 (job `efc9fca0`, limit 300): 299 tasks checked, 297 kept and read, 2 dropped.
- Batch 2 (job `a3af5e0a`, limit 1,000): 995 read, 4 dropped, and 1 that failed at first and was read on December 26 at 1:17 AM EST. 20 tasks compared with ClickUp, all the same.
- Replies inside comments are collected: 3,751 of 3,751 ([#2596](https://github.com/u2giants/theoracle/issues/2596), closed).
- The private-space rule passed its live check ([#2053](https://github.com/u2giants/theoracle/issues/2053), closed).
- A conversation keeps its turn after a database deadlock: [#2777](https://github.com/u2giants/theoracle/pull/2777), live since the release of December 26, about 7:05 PM EST.

**Not started**

- The next batch, limit 1,850. No job for it existed at about 7:30 PM EST on December 26. The release owner, the chat "Company brain architecture review", had agreed to start it once after midnight EST. If that chat is closed, its successor starts it.
- About 6,000 tasks after that batch. The missing count was 9,226, minus about 1,300 collected so far.
- The files of all these new tasks. The task collection does not fetch files.

No code is unfinished, and no branch of this session has unmerged code.

## 4. What did not work

- **Storing a task from ClickUp's single-task call.** Its file links look like passwords to the password check, which then blanks the whole task (37 of 37 sampled tasks with files). Use the workspace collection, which carries no file links.
- **Skipping tasks that hold only a name, list and status.** Of 10 such tasks sorted as knowledge, 8 held a usable fact. The rule would save less than $3, so it was not proposed.
- **Running batches while the daily limits are close.** On December 25 and 26, Oracle reached its $36 daily stop for the Muse models through OpenRouter. New messages then waited until midnight EST.
- **Asking a live question during a release.** It is cut off with a gateway error and leaves no trace. Check first that no drain is on.

## 5. Findings

- ClickUp returns short pages in the middle of its list, so a short page does not mean the end.
- A new batch skips stored tasks, so repeating it carries on where the last one stopped. The list runs from newest to oldest.
- Older tasks use the same job kinds as new messages and compete with them for the same daily money.
- Batch 2 cost about $0.25 to read its 61 knowledge tasks. The estimate for all missing tasks was $17 to $38, of which $8 to $17 was for files.
- Work order is set in [`intake/ingest.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/ingest.py), function `_threads`. A conversation that failed for its own reasons goes to the end of the line. To read one task at once, queue `intake_ingest` with `{"origin": "clickup", "thread_prefix": "<task id>"}`.

## 6. Next steps

1. **Check whether the 1,850 batch ran.** Look for `intake_collect` jobs with `payload->>'mode' = 'clickup_workspace'` created after December 26, 2026, 7:30 PM EST. You know the answer when the query shows one job with limit 1850, or none.
2. **If none, start it, one batch at a time.** Use `POST /intake/clickup/workspace-backfill` with `{"limit": 1850}` ([route](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/api/intake.py)). Start it only after midnight EST, when that day's Muse spending is under $12. Start none at $20 or above, none during a release, and none while the department reports are being written. The release owner gives the slot. It worked when the reply says `"queued": true`.
3. **Check the batch.** Count the tasks collected, read, dropped and left without a source, and compare 20 with ClickUp: task text, description and comments. It worked when every kept task has a source whose `read_state` is `read`, and all 20 match. Post the counts on #2555.
4. **Repeat steps 2 and 3** until a batch finds no new task. It worked when no task with status history lacks a task record, except tasks deleted in ClickUp.
5. **Fetch the files of the new tasks.** Use the content pass in [`intake/collect.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/collect.py), function `run_clickup_content`, with `task_ids` or in small batches, under the same spending rule. Reading ClickUp pictures is switched off; leave it off. It worked when the new tasks with files have content records.
6. **Make the ordinary collection fetch files of new tasks,** so the gap does not return. The smallest repair is described on #2555: at its end, the ordinary pass queues one content pass for exactly the tasks it stored. It worked when a new task with a PDF gets it without a manual request.
7. **Prove it with one answer** that cites a task from the missing group, then close #2555 and delete this file.

## 7. Constraints

- The repository is public: post counts only, no task names, staff names or task text.
- Read the live database with small, indexed queries. Avoid the session pooler on port 5432. On port 6543 use only `SET TRANSACTION READ ONLY` or `SET LOCAL` inside one transaction.
- A comment may be withdrawn only on a complete and successful list of its task's comments.
- Never add ClickUp's sign-in host to the allowed file hosts without telling the release owner.
- Send no message to staff for this work.
- Merge only when every check is green.

## 8. Access

- Database: the Supabase connector for Oracle.
- ClickUp, read only: 1Password vault `vibe_coding`, item "clickup.com API credentials".
- The brain's kept log (seven days): vault `vibe_coding`, item "Oracle intake cost log reader - production (read only)". How to use it: [deployment guide](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md), "Reading the Brain's log".
- To compare a task with ClickUp, use the repository's own functions: `task_comments` in [`intake/sizing.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/sizing.py) and `task_items` in [`intake/clickup.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/clickup.py). Compare each item's `content_hash` with `cmap.intake_item`.

## 9. Open questions and risks

- One task of batch 2 failed on December 25 at 3:16 PM EST for an unknown reason. The kept log has no error lines for that time. The second try worked.
- The remaining count is a calculation, not a fresh count.
- The live answer for #2053 said that part of its search did not finish. That is a speed matter, outside this work.

Posted by Claude chat "ClickUp fixes (8 review findings)" (e2bdda25) on edge-dev4
