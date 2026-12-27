---
summary: "AI spending limits for the Brain, the release of 9,272 held decision jobs, and the exception report (#1708): what is live, what waits, and the exact next checks."
kind: handoff
status: OPEN
read-when: "Releasing the held decision jobs, measuring what the Brain spends in a day, or working on #1708."
issue: 520
owner: claude/handoff-ai-spending
---

# AI spending, held decision jobs and the exception report

Written December 26, 2026, about 7:30 PM EST, on `edge-dev4`, by the chat "AI provider fixes (12 review findings)". This file is finished when tasks A to D in section 6 are done; task E lives on [#1708](https://github.com/u2giants/theoracle/issues/1708). It is part of step H5 of [#520](https://github.com/u2giants/theoracle/issues/520).

## 0. ⚠️ BUSINESS DECISIONS ONLY THE OWNER CAN MAKE

The coordinator puts both on the owner's page [Questions for Albert](https://claude.ai/artifact/HPPhzjVmFJRi5qUxeakGkW). Check that page first and do not ask them again in chat.

1. **How much Oracle may spend on AI in a day in total, and what happens at that amount** (Q170). Recommendation: decide after one to two weeks of real figures. It blocks only step 4 of task C; the limits below hold until then.
2. **A separate OpenRouter key for tests.** Recommendation: yes, because test runs share the key with the live Brain and blur its figures. Blocks nothing. Do not create a key before the owner's yes.

**Already settled — do NOT re-ask:**
- Direct AI credit that runs out is normal; calls go on through Straitly or OpenRouter. Never ask for a top-up.
- Q135, December 2026: when a direct account refuses, every Oracle job follows the ruled order (second key, OpenRouter, backup model).
- Q79, December 24, 2026: a one-time allowance is not an exception. The exception report counts only breaks from a standing rule.
- Only the owner changes a model or a seat, clears the two Luna route guards, or raises the $60 limit. The model `muse-spark-1.3-contributor` is retired; never use it.

## 1. What this application is

Oracle is POP Creations' internal Company Map. It reads company email, Teams chats, ClickUp tasks, meetings and orders, and answers staff questions with quoted proof. The Python part, the "Brain", reads with AI models. Repository: [u2giants/theoracle](https://github.com/u2giants/theoracle) (**public**). The Brain runs on Coolify; its database is Oracle's own Supabase project; the website runs on Vercel.

Words used here:
- **Job**: one row of `cmap.job` (`kind`, `state`, `payload`, `run_after`). Workers take the oldest job first.
- **decisions**: a job that looks for company decisions in a source that is already read. **resolve**: matches names to people, companies and items. **classify_extract**: the first reading of a source.
- **Muse**: the model `muse-ember-1.1`. Meta refuses its keys at present, so it runs through OpenRouter and costs money there.
- **Held jobs**: jobs dated January 31, 2027 on purpose, because their source is an email file that could be a private paper.
- **Release owner**: the one chat that may deploy the Brain and write to its database. The coordinator names it.

## 2. What we set out to do this session, and why

The job was to clear 12 review findings about AI providers and costs. 11 are closed; #1708 is open. Three pieces of work came out of it and go on: limits that keep money free for new messages, the careful release of the held jobs, and a true figure for what a day costs.

## 3. Current state — what is true right now

**Spending limits** ([configuration guide](https://github.com/u2giants/theoracle/blob/main/docs/configuration.md), [llm.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/llm.py)):
- Muse through OpenRouter stops at $36 in a New York day. New messages then wait until midnight; staff questions do not.
- The last $16 are kept for new messages, so old work pauses at $20. The live setting is `BRAIN_MUSE_OPENROUTER_RESERVE_USD=16`; the default in the code is 6.
- The whole OpenRouter key has $100 a day. With less than $15 left old work waits; with less than $5 left new messages wait too.
- **Merged, NOT live yet:** [#2848](https://github.com/u2giants/theoracle/pull/2848), commit [9e03b22e](https://github.com/u2giants/theoracle/commit/9e03b22e817863fd7770b1d7a83f3e85c0f6f91c), merged December 26, 7:25 PM EST with every test green. It makes name matching, contradictions, the count of private descriptions and the check of stored private messages pause at $20 as well. Before it only `decisions` paused. The release owner agreed to take it in the next release.

**The present decisions queue:** 4,143 jobs wait (7:26 PM EST, December 26). They paused at $20 at 4:21 AM that day and go on after midnight EST. From midnight to 4:21 AM 4,430 jobs were done with no failure.

**Held jobs** (counted 7:28 PM EST, December 26):

| Group | Count | State |
|---|---|---|
| Source closed earlier | 589 | Ended as done on December 26, old payload kept. Finished. |
| Decisions, file check passed | 9,272 | To be released in batches (task B). None released yet. |
| First readings, file check passed | 76 | To be released last (task B, step 7). |
| Decisions, file could not be read | 533 | **Stay held.** |
| First readings, file could not be read | 8 | **Stay held.** |
| Refused by the email file rule | 82 decisions, 1 first reading | **Stay held.** |
| Decisions, source closed since the clean-up | 9 | Not released by the statements. Stay held. |

51 very long files among the sources were checked in depth for pay and private papers: all 51 passed. The same check found 34 of 36 planted pay rows.

**Cost of one day**, December 25, 1:26 AM to December 26, 1:41 AM EST: the key spent $91.29, our own record says $69.57. Of the gap of $21.72 about $16 lies outside the test runs and about $5 belongs to a caller nobody has named. After 7 PM the two were about 2% apart. [Details on #520](https://github.com/u2giants/theoracle/issues/520#issuecomment-8086815555). That was not a normal working day.

**#1708:** designed, not built. Blocked on the accuracy of decision reading in [#768](https://github.com/u2giants/theoracle/issues/768): the last grade was 19 of 50, the bar is 45.

## 4. Everything we tried that did NOT work

- **Pausing only `decisions` at $20.** On December 26 name matching used $19.43 in 16 runs, the $36 stop came at 12:54 PM EST, and new messages waited until midnight. Hence #2848.
- **Pausing all old work at $20.** Rejected: `function_assign` serves new messages too and does not use Muse.
- **Matching only names from new messages after $20.** Not possible cheaply. A run takes documents, ClickUp, Teams and then email, each by id, so new messages have no turn of their own. `resolve_source(source_id)` handles one source but may ask the model.
- **Telling old mail and old ClickUp tasks from new ones by job kind.** They use the same kinds (`read_source`, `classify_extract`, `relations`).
- **Forecasting cost from an average per job.** $18 was wrong; it was then $20 to $27. Use about $0.0003 per passage.
- **Counting over whole tables** (`cmap.chunk`, `cmap.mention`) through the Supabase connection: times out. Use indexed queries or samples by id prefix.
- **Releasing held jobs while the present queue is full.** Workers take the oldest job first and held jobs are older, so they would jump ahead of present work.
- **Relying on [#2765](https://github.com/u2giants/theoracle/pull/2765) for the long files.** It covers only mail of October 24 to November 23 at first reading; that is why they got a check of their own.

## 5. Root causes and key findings

- Old work that asks Muse is listed in `MUSE_OLD_WORK_KINDS`, all old work in `OLD_WORK_KINDS`; `kinds_waiting_for_money` in [llm.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/llm.py) decides. The $20 pause works only while Meta refuses every key.
- What may still spend above $20 after #2848: new messages and files, meetings, the private-text check, the check of held reports; also old mail, old files and old ClickUp tasks that are read again. A name-matching run that has started goes on for at most 3,000 calls, about $1.20.
- A new message is checked for private lines inside `intake_ingest`, before it becomes a source Oracle can read ([private_talk.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/private_talk.py)). That is not paused at $20. `check_private_messages` covers only stored conversations and is started by hand.
- During the pause no `resolve` job starts, so names already known are not linked either, although that asks no model.
- The OpenRouter key's day runs from 7 PM to 7 PM EST. The $36 and $20 amounts, and `cmap.ai_cost_daily.day`, use the New York day. Do not mix them.
- `decisions` jobs check an unchecked email file against the private-paper rules before they read it (`email_files.may_read`).
- The map build uses Luna through Straitly, another account. It could fall back to Muse if Luna is refused.

## 6. Exact next steps

**A. After #2848 is live: check it for one day**
1. Ask the release owner when it went live. Done when you have the time and the running commit contains 9e03b22e.
2. On the next morning, read-only: Muse dollars by stage from `cmap.ai_cost_daily`, and `resolve` and `decisions` jobs finished per hour since midnight. Done when you can say whether name matching got a turn, or `decisions` took all $20 first.
3. At the end of that day read `names_waiting` in the payload of the last finished `resolve` job, and estimate the unlinked names from samples only. Done when you have both figures beside the ones from before: 593,361 set aside on purpose, at least 200,000 not yet matched.
4. Send both answers to the release owner and the coordinator. If name matching got no turn, propose a fix; do not raise a limit. Done when both have the message.

**B. Release the held jobs**
1. Count the present queue: `SELECT count(*) FROM cmap.job WHERE kind='decisions' AND state='queued' AND run_after < now() + interval '2 days'`. Go on only at 50 or fewer; else look again the next night.
2. Ask the release owner to run block B of the appendix with `('held-1', 200, true)` and to save the output. Done when it returned 200 rows.
3. When those jobs are done, read 20 results by hand: 10 with `likely` true, 10 with false. If fewer than 20 sources gave a decision, read all of them and ask for another 200. Done when 20 are read.
4. **Stop at once** if one shows pay, a private paper or a login: ask for block D and tell the coordinator. The permission also ends if the file check gets a version above 7.
5. Send the coordinator the outcome in counts only, no content.
6. Then batches of 2,000 (`('held-2', 2000, false)` and so on; the sixth has the rest, about 1,072). Read 10 results after each. Start a batch only when the day's Muse spending is under $12, and only when the queue is at 50 or fewer again; the statement refuses otherwise.
7. Last, block C: 76 first readings. The $20 pause does not cover them, so start them only with Muse spending under $12.
8. Done when no job with `held_by` beginning `private-papers-20261225` waits, except the 633 that stay held.

**C. Cost of a normal working day**
1. On December 29, 2026, or after the first ordinary working day, take that New York day from `cmap.ai_cost_daily`: dollars by stage and provider. Say how much came from new messages. Done when the stages add up to the day's total.
2. Compare with the key's own figure for the same hours. Done when both agree within about 5%, or the gap is named.
3. Propose to the coordinator and the release owner how many dollars to keep for new messages (now $16). If name matching or held batches ran heavily that day, say so and measure another day. **Change no limit yourself.** Done when both have the figure.
4. After one to two weeks of figures the coordinator puts Q170 to the owner. Build only what the answer says.

**D. Free linking of known names during the pause (optional)**
1. Get the release owner's yes. Start from `main` after [#2794](https://github.com/u2giants/theoracle/pull/2794), which changed the same functions and is merged; check open pull requests for others that touch them.
2. In `run_resolve` ([resolve.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/resolve/resolve.py)) run only `_link_known_names` and `_link_waiting_names` during the pause, skip `_resolve_batch` and `_describe`, and make sure the job does not queue itself again all day.
3. Done when a test shows no model call during the pause and no endless queueing, and links are made live after $20.

**E. #1708**
1. Wait until decision reading in #768 reaches 45 of 50.
2. Then test 50 passages of search-only sources, blind. 5 or more real breaks of a standing rule: build Part 1 of [the design](https://github.com/u2giants/theoracle/issues/1708#issuecomment-8043867486) without the order link. Fewer: close the issue and state in the report what it does not cover. Done when the issue is closed with live proof or with that statement.

## 7. Constraints and gotchas in force

- Only the release owner deploys, drains or writes to the live database. Make every write recoverable.
- These files under `apps/brain/brain` need the release owner's OK before an edit: `passage_index.py`, `questions.py`, `db.py`, `worker.py`, `__main__.py`, `graph/project.py`, `graph/communities.py`, `resolve/resolve.py`, `intake/retract.py`, `intake/collect.py`, `intake/clickup_restore.py`.
- Live reads: small, indexed, read-only, through the Supabase connection. Never the session pooler (port 5432).
- Merge only when every test is green; never wait for an AI review.
- The repository is public: no staff names, message text, pay or keys in any file or comment.
- Send no staff member a message and leave the interview bot off.
- No cheaper model without a blind quality test.

## 8. Access and environment

- Database reads: the Supabase connection for Oracle. Brain logs and settings on Coolify: read-only token; never print the raw settings list.
- Keys are in 1Password, vault `vibe_coding`. The OpenRouter key's own usage can be read with that key; pass it to a command by reference, never as text.
- GitHub as `u2giants`. Brain tests need a database and run in CI; lint and type checks also run locally.
- All work is pushed and merged. No scheduled check is left running: the three of this chat ended with it, and tasks A to C replace them.

## 9. Open questions and risks

- Who made about $5 of calls on the key on December 25 is unknown.
- `decisions` and `resolve` share the $20, so the present queue may take more than one more night.
- December 26: the pause covers `resolve` as a whole, because new names cannot be told apart cheaply. Agreed by the coordinator and the release owner.
- December 26: the coordinator allowed the held jobs in batches; that permission is for file check version 7 only.

## Appendix: statements for the release owner

The selections were tested; blocks B and C have never been run as updates. Run one block at a time, only when asked, and save every output. Nothing is deleted: the old payload and date stay inside each job.

```sql
------------------------------------------------------------------ B. release one batch of decisions
-- Expected rows: batch 1 = 200; batches 2 to 5 = 2000 each; batch 6 = the rest, about 1072. Total 9272 on December 26.
-- Set the two values in "p": batch 1 = ('held-1', 200, true); then ('held-2', 2000, false), ('held-3', 2000, false) ...
BEGIN;
SET LOCAL statement_timeout = '60s';
DO $$ BEGIN
  IF (SELECT count(*) FROM cmap.job WHERE kind = 'decisions' AND state = 'queued'
      AND run_after < now() + interval '2 days') > 50 THEN
    RAISE EXCEPTION 'the present decisions queue is not empty yet';
  END IF;
  IF EXISTS (SELECT 1 FROM cmap.job j JOIN cmap.source s ON s.id = (j.payload->>'source_id')::uuid
      WHERE j.state = 'queued' AND j.payload->>'held_by' LIKE 'private-papers-20261225%'
      AND s.file_check_version ~ '^[0-9]+$' AND s.file_check_version::int > 7) THEN
    RAISE EXCEPTION 'a newer file check has run: the go no longer counts';
  END IF;
END $$;
WITH p(batch, n, mixed) AS (VALUES ('held-1'::text, 200, true)),
ok AS (
  SELECT j.id, j.payload, j.run_after,
    row_number() OVER (PARTITION BY s.original_filename ~* '\.(xlsx|xls|xlsm|xlsb|csv|docx?|pdf|zip)$' ORDER BY md5(j.id::text)) AS r,
    COALESCE(s.original_filename ~* '\.(xlsx|xls|xlsm|xlsb|csv|docx?|pdf|zip)$', false) AS likely
  FROM cmap.job j JOIN cmap.source s ON s.id = (j.payload->>'source_id')::uuid
  WHERE j.state = 'queued' AND j.kind = 'decisions' AND j.run_after = '2027-01-31 12:00+00'
  AND j.payload->>'held_by' LIKE 'private-papers-20261225%'
  AND s.retracted_at IS NULL AND s.quarantine_reason IS NULL AND s.visibility_scope = 'workspace'
  AND s.read_error IS DISTINCT FROM 'skipped:email_text'
  AND ((s.file_check = 'passed' AND s.file_check_version IN ('7', 'hand'))
    OR (s.file_check = 'unreadable' AND s.file_check_version = 'hand'))
),
pick AS (
  SELECT ok.* FROM ok, p ORDER BY CASE WHEN p.mixed AND ok.likely AND ok.r <= p.n / 2 THEN 0 ELSE 1 END, md5(ok.id::text)
  LIMIT (SELECT n FROM p)
)
UPDATE cmap.job j SET run_after = now(),
  payload = (j.payload - 'held_by' - 'hold' - 'held_run_after') || jsonb_build_object(
    'release_batch', p.batch, 'was_held', k.payload, 'was_run_after', k.run_after)
FROM pick k, p WHERE j.id = k.id AND j.state = 'queued'
RETURNING j.id, p.batch, k.likely, k.payload AS old_payload, k.run_after AS old_run_after;
COMMIT;

------------------------------------------------------------------ C. the first readings, last of all
-- The $20 decisions pause does not cover these; only the $36 stop does.
BEGIN;
SET LOCAL statement_timeout = '60s';
WITH ok AS (
  SELECT j.id, j.payload, j.run_after FROM cmap.job j
  JOIN cmap.source s ON s.id = (j.payload->>'source_id')::uuid
  WHERE j.state = 'queued' AND j.kind = 'classify_extract' AND j.run_after = '2027-01-31 12:00+00'
  AND j.payload->>'held_by' LIKE 'private-papers-20261225%'
  AND s.retracted_at IS NULL AND s.quarantine_reason IS NULL AND s.visibility_scope = 'workspace'
  AND s.read_error IS DISTINCT FROM 'skipped:email_text'
  AND s.file_check = 'passed' AND s.file_check_version IN ('7', 'hand')
)
UPDATE cmap.job j SET run_after = now(),
  payload = (j.payload - 'held_by' - 'hold' - 'held_run_after') || jsonb_build_object(
    'release_batch', 'held-classify', 'was_held', ok.payload, 'was_run_after', ok.run_after)
FROM ok WHERE j.id = ok.id
RETURNING j.id, ok.payload AS old_payload, ok.run_after AS old_run_after;
-- Expected 76 rows.
COMMIT;

------------------------------------------------------------------ D. stop: hold again whatever of a batch has not started
-- UPDATE cmap.job SET run_after = (payload->>'was_run_after')::timestamptz, payload = payload->'was_held'
--   WHERE state = 'queued' AND payload ? 'release_batch' RETURNING id;

```
