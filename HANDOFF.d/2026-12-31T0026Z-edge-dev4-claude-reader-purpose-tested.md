---
issue: 3070
status: OPEN
owner: docs/handoff-3070-reader
---

# Oracle's reader does not know its job: cause shown, two wordings tested, nothing built

Written December 30, 2026, 7:26 PM EST by the Claude chat "Find what Oracle sends to AI for nothing (#3070)", which worked for
the release owner, the chat "Company brain architecture review". Repository: <https://github.com/u2giants/theoracle>. It is
public: put no company text, names of people or private ids in it.

## 0. Business decisions only the owner can make

None that this work can put to Albert yet. By order of the coordinator and the release owner, he reads
[oracle_brain_broken.md](https://github.com/u2giants/theoracle/blob/main/oracle_brain_broken.md) first. Later, step 4 in
section 6 needs his word on one amount: reading everything again, about $700 to $1,200, or the cheaper repair, about $11.
Recommendation: the cheaper repair.

Already settled, do not ask again:

- December 30: no rule about numbers, and not "a number becomes a detail of a fact". Albert: "a fix just one level deep".
- December 30: "pay only for names with a fact" is dropped as the fix. Albert: "you are treating a symptom and not the disease."
- December 30: Q215, which model matches names, is answered: Gemini Decision 2 with DeepSeek as stand-in. Another chat builds it.

## 1. What this application is

Oracle reads POP Creations' email, chats, tasks and files and answers staff questions about how the company works. POP designs
licensed home goods, has them made by factories and sells them to retailers. The part that matters here is the "brain", a
Python service in [apps/brain](https://github.com/u2giants/theoracle/tree/main/apps/brain), hosted on Coolify, with a Supabase
Postgres database (schema `cmap`). For each passage of text it runs these steps in order:

1. **Read** (`flat`): list the named things in the passage. Instruction:
   [flat_extract.md](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/prompts/flat_extract.md).
2. **Facts** (`relations`): record how those things relate, each with a quote.
3. **Match** (`resolve`): decide whether a name is a thing already known. A paid model decides unclear cases.
4. **Describe**: write an entry for a thing seen often enough.
5. **Reports and answers.**

## 2. What we set out to do, and why

Oracle spent about $45 on December 29 on five kinds of AI work, and about $24 of it bought nothing. It even paid an AI to decide
whether two bare numbers are the same thing. Albert wanted the cause, not a patch. The issue is
[#3070](https://github.com/u2giants/theoracle/issues/3070). This chat measured the waste, looked for the cause and tested
corrections outside the live system.

## 3. Current state

| Piece | State |
| --- | --- |
| Live brain | Unchanged by this work. No branch, draft or code exists. |
| Cause and first test | Done: [comment](https://github.com/u2giants/theoracle/issues/3070#issuecomment-8233800451) |
| Second wording | Done, misses the bar: [comment](https://github.com/u2giants/theoracle/issues/3070#issuecomment-8235556559) |
| Test record, both rounds | Merged: [record](https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/2026-12-30-reader-purpose.md) |
| Core problems | Merged into [oracle_brain_broken.md](https://github.com/u2giants/theoracle/blob/main/oracle_brain_broken.md): how the reader got this far, 40 of 57 instructions never say what POP does, and that no step learns from the next one |
| Repeated work | [#3085](https://github.com/u2giants/theoracle/issues/3085). Report rebuilds and repeated report checks: chat "Fix Oracle blank reports (#1921)". Reading unchanged text again: **no owner**. |
| Sorting passages into business areas before reading | [#3115](https://github.com/u2giants/theoracle/issues/3115), built by the chat "Test decision models on three costly Oracle jobs". It leaves the reading instruction alone. |
| Repair of the stored entries | Not started, see section 6 |

Test money: $3 allowed by the release owner, $2.84 spent.

## 4. What did not work

- **"No paid call without a fact."** It stops about 41% of the matching calls, but the reader keeps collecting: 164 of 194 bare
  numbers stayed. Dropped.
- **Telling the reader the purpose, first wording.** Bare numbers fell from 194 to 11 and no answer was lost. It also lost about
  15 in 100 useful names beyond chance: people in messages, customers and items in table rows, documents.
- **Second wording,** which says why those names matter. Bare numbers 98 to 6, no answer lost, more order numbers found (60 of 69
  against 37). But 104 of 469 useful names were left out, against 27 between two runs of today's reader, and list choices did
  not fall.
- **Purpose and fact condition together:** hardly fewer bare numbers than purpose alone, and more useful names lost.
- **Rereading only the affected passages:** 70 of 90 hold a useless entry, so it saves little.
- **Judging by the evidence saved with answers:** only about 16 different staff questions were behind "the last 60 questions".

## 5. Root causes and key findings

- The reader was written on October 28 as a stand-in for an outside labelling service. On December 1 that service was removed
  ([commit 1da86e1c](https://github.com/u2giants/theoracle/commit/1da86e1c)) and the stand-in became the main reader with the
  same instruction.
- Readers were chosen by how many names they found, so a reader that lists everything wins.
- The locked list of 16 kinds did not pull the reader back. Giving "Metric" the meaning "a measure the business steers by" helped
  at the reading step: 346 of 430 useful names kept instead of 306 (today's second run: 404). Its facts and answers are not tested.
- What the losses share: people only copied in, a second code of a customer already named, colour codes, and product lists in
  contracts or price lists. The products a contract allows do matter.
- In tables, plain code already reads key columns without a model. It found 18 of the 23 item numbers the first wording missed.
- **Cheaper repair:** stored entries shown to the model 40 at a time, with kind, name and one quote. Of 1,273 judged entries it
  marked 170 of 172 bare numbers, 66 of 94 loose pieces and 49 of 92 list choices, and 81 of 915 useful ones by mistake. About
  $11 for all 536,000.

## 6. Exact next steps

1. **Wait until Albert has read [oracle_brain_broken.md](https://github.com/u2giants/theoracle/blob/main/oracle_brain_broken.md)**,
   then ask the chats "Overspending Oracle job misunderstanding, issues 3070 and 3071" (coordinator) and "Company brain
   architecture review" (release owner) which direction he chose. You'll know it worked when his words are on #3070.
2. **If the reader keeps its present job,** test one design, not another wording on the same passages: the second wording with the
   changed "Metric", with table codes, customers and contract product lists taken by plain code. Use new passages and two runs of
   today's reader. Bar: bare numbers and list choices near the level of the first wording, useful names lost no more than between
   two runs of today's reader, no answer lost. You'll know it worked when the table on #3070 meets every point.
3. **If he chooses another base** (situations of work instead of names), close this path on #3070 with a link to the new plan.
   You'll know it worked when #3070 names that plan.
4. **Repair the stored entries only after 2 or 3 is live.** Add a second check to the cheap repair (for example: no fact, not an
   order or item code, marked useless twice), hide instead of delete, and keep a way back. Put the amount to Albert first. You'll
   know it worked when a blind sample of 200 hidden entries holds no useful customer, factory, person, item or order.
5. **Find an owner for reading unchanged text again** in [#3085](https://github.com/u2giants/theoracle/issues/3085), about $4.2 on
   December 29. You'll know it worked when an unchanged passage is not paid for twice on one live day.
6. **Take in the figures of "Task 6",** which counts names and descriptions again on December 31 at about 12:02 PM EST. It will
   send them to the old chat, so ask for them if they are not on #3070. You'll know it worked when they are.
7. **Report the index fault.** On December 30, `ai-doc-health --fix-index` changed far more of
   [docs/INDEX.md](https://github.com/u2giants/theoracle/blob/main/docs/INDEX.md) than the new record: 11 lines added, 16 removed,
   several of them valid. Reproduce it, then open an issue in <https://github.com/popcre/ai-devops>. Until then add your own row
   by hand. You'll know it worked when the tool changes only the rows of changed files.

## 7. Constraints and gotchas in force

- Build nothing in `apps/brain` and merge nothing to the reader before Albert has read the document. The release owner approves
  brain changes and alone releases the brain and queues jobs. Do not drain, pin or deploy.
- Database: reads only, one query at a time, under 30 seconds.
- Test money: ask the release owner before spending more.
- AI models are Albert's choice. No rule and no example that singles out numbers.
- A passage labelled "chatter" at 0.8 or more is not read at all
  ([flat.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/extract/flat.py)), so check that label apart in any
  change there.
- The model host can be slow: one run took 13 minutes instead of 2. The test runner resumes where it stopped.

## 8. Access and environment

- Database: the Supabase connector for Oracle's project.
- Test key: 1Password vault `vibe_coding`, item "OpenRouter API Key - The Oracle TESTS ONLY ($10 a day)". Never Oracle's own key.
- Private evidence, with passages, both wordings, runner, judges' sheets and scores:
  `Dropbox/ai/bake-offs/theoracle/2026-12-30-reader-purpose-round-2.zip` (63 files, SHA-256 starts `6c50e51f213f4f4a`), and the
  working folder `Dropbox/ai/oracle-private/2026-12-30-3070-purpose-test`. Second wording: `flat_purpose3.md`; with the changed
  "Metric": `flat_purpose3m.md`; cheap repair: `triage.py`.

## 9. Open questions and risks

- The two blind judges are the same model, so their agreement is not independent proof.
- Message facts had one pass in the test; live has three and knows the people. Matching was not replayed.
- The $700 to $1,200 is an estimate from 1 in 64 passages and leaves out matching and describing.
- A better instruction changes only new text. Old entries stay until step 4.
- The older handoff of this issue,
  [December 30, 2:06 PM EST](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-30T1906Z-edge-dev4-claude-oracle-does-not-know-its-job.md),
  also covers the matching model, Google's free channel and the DeepSeek hosts. Those belong to other chats, so it stays.
