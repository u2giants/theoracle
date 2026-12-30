---
issue: 520
status: OPEN
owner: claude/520-process-reading-handoff (closed session); next owner is the session that runs the second trial
---

# Process reading: second trial of 40, then the backlog

## 0. Business decisions only the owner can make

None. Nothing in this workstream needs the owner. Already settled, do not ask again:

- Read the whole backlog, newest documents first, for at most $30 in all, trials included (Dec 25, 2026).
- Work that fits no known process is kept apart as "not named yet" and stays out of answers (Dec 25, 2026).
- Evaluation questions ([issue 546](https://github.com/u2giants/theoracle/issues/546)) wait until all documents are in and the owner has checked them.

## 1. What this application is

The Oracle reads POP Creations' emails, chats and documents and answers staff questions about how the company works. The "brain" is a Python service ([apps/brain](https://github.com/u2giants/theoracle/tree/main/apps/brain)) on Coolify. Its data is in Oracle's own Supabase project (schema `cmap`). The web app is on Vercel.

One of the brain's jobs, `process_pass`, turns a document that explains how work is done into ordered steps of a named process ([code](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/process_pass.py), [instructions to the model](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/prompts/process_pass.md)). The steps are shown to everyone and used in answers.

Words used below: a *flow* is one process (`cmap.process_flow`); its *steps* are rows of `cmap.flow_step`; a step's *proof* is a list of quoted sentences (`cmap.mention` and `cmap.relation`). The *release owner* is the session that alone releases, restarts and queues jobs for the brain; the *coordinator* hands out the work.

## 2. What we set out to do, and why

An early run stored facts about single orders as if they were ways of working. It was taken out again. [Pull request 2531](https://github.com/u2giants/theoracle/pull/2531) then made the job first decide whether a document is a way of working at all. A trial of 40 documents, checked by hand, had to pass before the backlog of 8,058 documents is read. Pass limit: at most 2 of 20 wrong.

## 3. Current state

- **Trial 1 did not pass.** Job `428f9c5c-8009-4ece-8cc9-7591b4c27c94`, Dec 26, 9:29 AM EST: 35 of 40 right, 1 wrong, 4 lost. Excerpts of 26 texts were read; the other 14 were judged by their stored steps.
- **The fix is [pull request 2866](https://github.com/u2giants/theoracle/pull/2866).** Look at its state first: if it is still open, merge it when every test passes. It is not live until the release owner releases the brain. It does three things:
  1. standing notes printed under order emails count as a way of working;
  2. a question, a proposal or an option to choose from is no step;
  3. a new step whose sentence a stored step already quotes in full adds its proof to that step.
- **The fix was tried without storing anything.** On the texts of trial 1 (38; the 2 pictures left out): none lost, 2 wrong (the booking email `4bf3630b` and the chat `e847577a`). On 99 other texts: 5 more accepted and 1 more refused than with the previous instructions; those changes were judged from their titles and steps, no clear mistake seen.
- **Price.** `cmap.ai_cost_daily`, stage `process`, holds the cost per day. On the day of trial 1 it shows 41 calls and $0.069. Everything so far, tests included, is about $2.25 of the $30. At $0.0017 to $0.0036 a document the backlog costs $14 to $29.
- **Repeats already stored,** counted Dec 26 with the rule of the fix: 946 of 5,601 steps, in the 103 flows with more than one document, would join another step. 306 of those 946 have no step name. In all, 2,136 of 6,421 steps have no name, so most of these are not repeats. Largest: 171 of 519, 98 of 227, and "Sample Submission" (flow `4099467c-77d7-406a-8709-f48ab0aeaf0f`) 74 of 95. **Nothing was cleaned.**
- 110 steps in those flows cite only proof that no longer exists. Found while counting; not looked into.
- The job whose id begins `764eb995` is queued and held until Jan 31, 2027. While it exists the automatic sweep does not start. **Do not remove or start it before a hand check passes.**

## 4. What did not work

- **A separate opening paragraph about standing rules, with "when in doubt choose other, but never when a standing rule is there".** It found all 4 lost emails, but on the 99 texts it let in about 10 more, at least 4 of them wrong (artwork notes of one item, packing of one item, a target date, a bank's wire text). What works is one sentence inside the description of "way of working".
- **Joining steps when either quote holds the other.** A longer sentence can hold a real new step; an existing test shows it. Only "the new quote stands inside a stored one" is used.
- **Judging a result by its stored steps.** The coordinator no longer accepts it. Read the full source.
- **Leaving out all pictures.** 3 of 62 were real procedures, so pictures are judged like texts.
- **Renumbering steps in one update.** It breaks the unique key on flow and position; do it in two passes.

## 5. Root causes and key findings

- Steps were matched only by their Step entity (`_merge_steps` in [process_pass.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/process_pass.py)). A third of the steps have none, so each email with the same printed rule added them again. The new part is `_add_repeats` in [pull request 2866](https://github.com/u2giants/theoracle/pull/2866/files).
- The chat `e847577a` holds our own assistant's question about a design that is not built. Four stored steps come from it: flow `ec41078e-354c-439a-a2b3-22a922306c90`, positions 70 to 73. Position 74 (a concept can go back) is real. The flow is marked as a single case and has no summarised main steps. Whether these steps show on a flow page or reached an answer was **not checked**.
- A change of the instructions makes the 40 documents of trial 1 pending again. Reading them again also joins their repeats.
- Two automatic changes landed after 2531: [2810](https://github.com/u2giants/theoracle/pull/2810) and [2820](https://github.com/u2giants/theoracle/pull/2820). The first concerns how a disagreement between documents is proven; the second how a run is started. Neither changes what counts as a way of working.

## 6. Exact next steps

1. Merge [2866](https://github.com/u2giants/theoracle/pull/2866) if it is open and green, and give the release owner its number. *You will know it worked when* it is merged and the live brain runs it.
2. **Fix the draw and write it down on [issue 520](https://github.com/u2giants/theoracle/issues/520), ids only, before the run.** Take the pending documents that trial 1 did not read, sort by `md5(id::text || 'process-draw-2')`, take the first 40. "Pending" is `_pending_source_ids` in process_pass.py. *Worked when* 40 ids are on the issue before any of them is read.
3. The release owner runs those 40 and, apart from them, the 5 failed ones: `e847577a-b10f-4df1-b662-b2829c458cb3`, `3c0fc17f-a25f-4c87-aebb-bc6a05000a5c`, `d9cb9f3d-d1c4-4922-849b-13fbfba58449`, `69da05aa-1b68-4c83-8ac4-0f43d97fe711`, `bd761082-62cd-4d16-ad9b-02582de78901`. A job with `source_id` in its payload reads exactly one document; a job with `limit` reads the newest ones, which is not this draw. If the run uses Muse, start only while that day's Muse spending is under $12 (it used gpt-6-luna so far). *Worked when* each document has a `process_pass` mark in `cmap.source.read_notes` with the hash of the new instructions.
4. Read the **full source** of all 40 and compare it with what was stored. Count right, wrong and lost; count the 5 separately; add the cost from `cmap.ai_cost_daily` (before and after the run). Pass limit as before: at most 2 of 20. *Worked when* the coordinator and the release owner have the counts.
5. Repair what is stored. Read 20 of the 946 joins by hand and show them to the release owner **before anything is deleted**; save the old rows first so it can be undone; then join. The printed quality rule must end as one set of steps with all its emails as proof. *Worked when* the count of repeats is 0 and the undo was tried in a transaction that was rolled back.
6. Check whether positions 70 to 73 of flow `ec41078e` show on a flow page or in an answer, and take them out by the normal route. Reading that chat again first removes the steps that rest only on it, but the fix still accepted this chat in the last try, so look at the result. *Worked when* no step comes from the question.
7. If trial 2 passes: the backlog, newest first, in about 3 days, without slowing name linking or answers. The payload takes `runs_per_day`; one run reads at most 100. Watch the cost and stop before $30 in all. The held job `764eb995` is then released or replaced by the release owner. *Worked when* a run reports `left: 0`.
8. Afterwards: texts "not named yet" (status `unnamed`) get a name once several agree on it, and are read again. Then clear the 56 steps whose last copy is gone (save the old rows first), split the 769 remaining steps by reason, count again, and check the recommendations page signed in ([issue 2263](https://github.com/u2giants/theoracle/issues/2263), [issue 2370](https://github.com/u2giants/theoracle/issues/2370)). *Worked when* 2263 shows the new counts.

## 7. Constraints and gotchas

- Only the release owner releases, restarts and queues jobs. No normal run starts before a hand check passes.
- Database reads are small and read-only, by key; large joins time out. No write without saved old rows. The table structure needs no change.
- This repository is public: ids only, no names and no message text.
- Never merge on red. Do not wait for the AI review.
- The brain's database tests run only in the checks on GitHub, not on a workstation without Postgres.
- Files that did not pass the private-paper check are never read by this job; the code enforces it. Keep it so.

## 8. Access and environment

- Oracle's Supabase project through its read-only connection.
- Tries without storing use the Straitly key in 1Password, vault `vibe_coding`, item id `pwgjqcigt4mzv7lzmom2ocvrki`. Do not use Oracle's own OpenRouter key for tries.
- Private material is in the owner's Dropbox, folder `ai/oracle-issue-520-private/process-reading` (not on GitHub because it holds message text): the saved rows and the undo of the run that was taken out; the saved texts of the tries; `trial.py` (the 99 texts) and `trial40.py` (the texts of trial 1), which read them with the current instructions and store nothing; `cmp2.py`, which compares two results; `count.py`, which counts the repeats. Paths stand at the top of each script; set them first. Keep the folder until the release owner says it may go.

## 9. Open questions and risks

- The dearest estimate ($29) plus the $2.25 spent is over the limit. The true mix is probably cheaper; watch it.
- One text named its process with a whole sentence, because that sentence is stored as a process name. Seen once, not fixed.
- The branch link of a step (`branch_of`, a position) is not renumbered when steps of another document are placed in between. Seen in the code; not proven on live data; not fixed.
- [Issue 546](https://github.com/u2giants/theoracle/issues/546) stays open: it waits for the owner's check of the evaluation questions.
