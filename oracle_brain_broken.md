---
summary: "What is wrong with Oracle's brain at the root: one disease, its core design problems with proof, and which known faults are only symptoms."
kind: living
status: open
read-when: before repairing, extending or paying for any part of the brain; when a fault looks like one more instance; deciding what Oracle should be built around
---

# Oracle's brain is broken: the core problems

Started December 30, 2026, by the coordinator chat for Albert Hazan. His order: "This looks like you are treating a symptom and not the disease. you are scratching the surface instead of finding the root cause. let's build a document to put all the core problems / logic problems we have with this system."

This file lists causes, not single bugs, and holds no repair plan yet. Each problem is marked **Proven** (measured, or read in the code), **Partly proven**, or **My reading** (fits the evidence, not tested). Figures are live values of December 30, 2026, unless a date is given; shares of the largest tables come from the database's own samples. This repository is public: no names, no message text.

**Every chat may add to this file.** Put in core faults of design, structure or logic, not single bugs:

1. Start from the newest `main`, change only this file, and open one small pull request. Merge it yourself when the checks are green. On a conflict keep both sides.
2. A new cause goes into section 2 under the next free number; more proof goes under the problem it belongs to; a fault that follows from a listed cause goes into section 3.
3. Give the evidence (file, issue or measurement) and mark it Proven, Partly proven or My reading. End your addition with your chat's title and the date.
4. Never delete another chat's finding. If you can disprove it, write that under it with the proof.

## 1. The disease

**Oracle was built to collect everything first and understand it later. "Later" never came.**

The goal was right: "how work actually flows across departments, who hands what to whom, where the hand-offs break" ([plan](plan_oracle_company_map.md), Part 1). The machine does something else. It cuts every email, chat, task and file into small passages and asks of each: *which names are in here?* It then matches the names, describes them, links them, groups them and summarizes the groups. Nobody asks what was going on, who needed what from whom, or whether it matters to running the company.

| What Oracle has collected | Amount |
| --- | --- |
| Times it saw a name | 11.3 million |
| "Things" it made from them | 536,000 |
| Links between things | 2.1 million |
| Repeated work processes it can describe | **102** |
| Conversations read for "who is asking, and why" | **one run, 155 requests, on December 17** |

### Why it asked an AI whether 16 and 1.6 are the same

1. The two names looked alike once the punctuation was dropped.
2. Numbers were names, because the reader is told to list every "number, KPI, quantity, time or cost" as a thing.
3. The reader did not know better, because its instruction never says what Oracle is for or what POP does. Neither do the matching and describing instructions.
4. Nobody missed that, because the list of 16 kinds of things was carried over from the older Oracle. It was not derived from what POP needs to know.
5. Nobody noticed the result, because success was measured by steps built and tests passed, never by "does Oracle understand the business better now?"

Levels 1 to 4 are proven; level 5 is my reading.

**Test of December 30** (196 passages, [#3070](https://github.com/u2giants/theoracle/issues/3070)). The reader was told what Oracle is for, with no word about numbers. Bare numbers taken for things fell from 194 to 11. The rule "pay only when there is a recorded fact" still left 164. So the missing purpose is a cause, and the fact rule treats a symptom. The new wording is not ready: beyond chance it also loses about 15 of 100 useful names.

## 2. The core problems

### A. What it reads for

**1. Oracle does not know its job. Proven.**
The purpose is written in [AGENTS.md section 0](AGENTS.md), for the people and AIs who build Oracle. It is missing from the three instructions behind the most work: read, match, describe. Numbers, file names, half sentences and drop-down choices become things for the same reason. 40% of all things were seen exactly once.

**2. Nobody defined what Oracle must know. Partly proven.**
No list says "to run licensing, Oracle must know these things". So no step can say "this is not my job" or "this is still missing". Everything is equally worth reading, matching and paying for. The carried-over list of kinds is proven; that this lets the noise in is my reading.

**3. It reads passages, not situations. Proven in the code; the effect is my reading.**
Work at POP happens in situations: a sample is late, a buyer wants a change, an approval is waiting. A situation runs across emails, chats, tasks and system records for weeks. Oracle reads about 400 words at a time and stores separate statements. A conversation is stored as one whole version, so one new reply makes Oracle read the whole thread again. The map has no single place for "this sample, what was asked, by whom, what it waits for, how it ended". Oracle can trace an item through the systems, but that runs beside the map and does not shape it.

**4. "Who is asking, and why" was built, run once and forgotten. Proven.**
On December 17 Albert said the system must understand "who is asking the question and for their job why do they need this information". That day a step was built for exactly this. It ran once, for 26 minutes, over 155 requests, and was marked live. Nothing starts it by itself, and no reading, matching, report or answer step uses its results. Oracle holds 103,000 conversations. One part does live on: the learned job of each person, which some steps see.

The same happened to Albert's own example: 3D sampling is budgeted at 15 days and takes 21, so suggest changing the stage. The step that compares planned with actual time also has to be started by hand. Its 27 findings of December 17 appear on no page and in no answer.

### B. What it makes of it

**5. The links say almost nothing. Proven.**
91% of the 2.1 million links are one catch-all kind, "applies to". The links that would show how work flows are rare: hand-offs 0.6%, order of steps 0.5%, causes 0.08%. When 200 catch-all links were checked on December 2, **90% showed no real relationship at all** ([record](docs/verification/context-layer-relation-quality.md)). The conclusion then was that re-labelling could not help. The machine kept making them, and there are now more than 20 times as many.

**6. It has no sense of how things move on. Partly proven.**
An order that was "waiting" on Monday and "shipped" on Friday is normal life. Oracle stores two loose statements and compares them. Of 339,000 stored comparisons, 97% say "changed over time" and about 0.05% are true contradictions. The search compares each statement about a name with every other one and never ends ([#3004](https://github.com/u2giants/theoracle/issues/3004)).

Nobody read those 97%. A rule in the code ([contradictions.py](apps/brain/brain/contradictions.py), `_changed_over_time`) decides them: two statements about the same name with different dates are stored as "the claim changed over time". Only a rule against a practice is still read by a model. So two unrelated remarks become a "change", and a real disagreement between two dates is never noticed. Of 338,698 stored comparisons, 330,230 are of this kind and 73 are open disagreements between statements. Proven in the code and by count. (Chat "Task 8: name linking after the release (#768)", December 30.)

**7. It cannot tell the rule from the noise. Partly proven.**
99.9% of the sources are marked "what people do" and 0.07% "how it should be done". Without the wanted way, Oracle can rarely say that something is going wrong. Answers are told to put rules first, but the map itself is mostly volume.

**8. It sets routine work aside, though the patterns are in it. The setting is proven; the effect is my reading.**
46% of conversations are marked routine: searchable, but kept out of the map, because one order does not explain how the company operates. One order does not. Two hundred do: late stages, repeated rejections and wrong hand-offs show up only when routine work is counted. The system records that could be counted (146,000 dated events) feed separate tools instead.

**9. The big picture is a summary of the pile. Partly proven.**
Reports are written about groups of things that a formula puts together, and the groups shift at every build, so nearly every report is rewritten even where nothing new was learned. In a check on December 25, 83 of 357 findings cited no document that mentions what they are about ([#2448](https://github.com/u2giants/theoracle/issues/2448)). Oracle has made 301 recommendations; all are still marked "proposed".

A report also cannot say what it rests on. Its source list holds everything its writer was shown, including summaries that rest on thousands of emails: a median of 8,364 sources for a topic report and about 47,000 for a department. So when one private line is cut from one email, 119 to 201 reports are taken off view and read again. One cut that removed no old line still held 119 reports. (Chat "Fix Oracle blank reports (#1921)", measured December 29 and 30, [#3085](https://github.com/u2giants/theoracle/issues/3085).)

### C. How it learns, and how we build it

**10. Nobody measures whether it is right, and it hardly learns. Proven.**

- No approved test questions exist: 0 of 83. The last official self-test was on November 12: 0.49 of 1, against a target of 0.6.
- In a test on December 28, answers with the whole map covered 63% of the expected points, and without it 56%. That gap may be chance ([record](evals/bakeoffs/2026-12-28-fresh-search.md)). Matching and describing names cost $44 and $30 on the last two full days.
- What it learned from people so far: 8 corrections, 1 lesson about people, no comments on answers. Feedback lands in six separate places ([#2648](https://github.com/u2giants/theoracle/issues/2648)).
- It wrote about 163,000 questions for staff by itself. 99% were thrown away.

Part of this is deliberate: staff review comes last, by Albert's order. It still means that everything above was built without knowing whether it helps.

**11. We build the way Oracle thinks: collect first, patch later. The counts are proven; the judgment is mine.**

- Of 1,932 changes since October 27, 933 are named fixes and 260 new features.
- Numbers alone were patched twice before anyone asked why they were things.
- There are now 58 separate AI instructions. Many only check or repair what an earlier one did.
- "Done" meant the code was merged, its tests passed and it ran once. Problem 4 shows what that is worth.
- This coordinator did it too: "build reports nightly" and "pay only for names with a fact" were passed on as repairs.

**12. The reviews asked "does it match the plan?", never "does it serve the purpose?" The review is proven; that this is why it was missed is a reading.**
Albert asked how three very smart models could miss something so simple. The one review found of the reading step, by one Opus session on October 28, checked the code against the plan and answered about two minutes after the request ([#245](https://github.com/u2giants/theoracle/issues/245)). The plan had already fixed the list of kinds as "Locked". No review of that original plan by the two other models was found; both reviewed later plans built on it. (Chat "Overspending Oracle job misunderstanding, issues 3070 and 3071", December 30.)

**13. It does not take back its own conclusions. Proven for its findings about disagreements and loops; that it holds elsewhere is my reading.**
A stored finding does not record which version of the rules made it, and almost no step judges it again when the rules improve (the exception is links that allow only one target, [bitemporal.py](apps/brain/brain/resolve/bitemporal.py)). Otherwise it goes only when its source is withdrawn, when a person corrects it, or when somebody writes a one-time clean-up by hand (such as [139](apps/brain/brain/sql/139_false_disagreements.sql) and [152](apps/brain/brain/sql/152_gaps_about_different_things.sql)). Each repair therefore stops new mistakes and leaves the old ones standing. Example: under today's rules about 109 of 348 stored loops would not be written ([#2857](https://github.com/u2giants/theoracle/issues/2857)), yet they stay open, as do 281 questions for staff that came from loops. (Chat "Task 8: name linking after the release (#768)", December 30.)

**14. Each new piece makes it go through the whole pile again. The times are proven; the cause is partly proven.**
The steps after reading (map, departments, reports, contradictions, recommendations) mostly work on the whole map instead of on what is new. In the two days to December 30, 1:15 PM EST, they kept their one worker busy for about 2,370 of 2,880 minutes. Ten report builds took two hours each on average. Fifteen contradiction scans took 717 minutes, and the last four found 3 to 5 conflicts each ([#3004](https://github.com/u2giants/theoracle/issues/3004)). A step waits up to six hours for their turn, and the disk reading competes with staff questions. So the cost grows with everything ever collected, not with what POP learned today. (Chat "Task 8: name linking after the release (#768)", December 30.)

## 3. Known faults that are only symptoms

Repairing these can save money or trouble. None of it makes Oracle understand more. The right-hand column is my reading.

| Symptom | Comes from problem |
| --- | --- |
| Bare numbers, file names and list choices become things | 1, 2 |
| About $24 of $45 spent on five kinds of work on December 29 bought nothing | 1, 2, 3, 9 |
| 64% of the passages read that day were text it had already read: a new reply makes the whole thread new ([#3085](https://github.com/u2giants/theoracle/issues/3085)) | 3 |
| Reports were rebuilt five times that day and checked for private words again each time | 9 |
| About two thirds of the private-talk checks on December 29 (8,400 of 12,562) read text already marked private, to see whether a report still tells it | 9 |
| 57% of the text in the message checks that could be rebuilt had been read before | 3 |
| The search for contradictions never ends | 6 |
| Double names, wrong first names, wrong joins | 1, 3 |
| Loops in the order of steps: 17 of 20 longer ones read by hand were wrong links ([#2857](https://github.com/u2giants/theoracle/issues/2857)) | 5 |
| Slow answers (about 72 seconds), and 17 of 40 lost part of their search | the size of the pile: 1, 2, 5 |
| Which AI model matches names (Q215) | 1, 2: many of these names should not exist |

**One symptom has a date.** The checks for private talk share a limit of $30 a month. At today's pace January needs $80 to $100, so the money runs out about January 10. New conversations then wait unread and reports held for a check stay hidden. This needs a decision before then, whatever happens to the causes.

## 4. What works and must be kept

- Every fact keeps its exact quote and source.
- Email, chats, ClickUp, files and system records do arrive, in English and Chinese.
- Private talk is cut out before reading.
- Each person's job is known for nearly all internal people.
- Items and orders can be traced through the systems.
- POP's business rules are read as rules, not as opinions.

## 5. How to recognize a real cure

A proposal is a cure only when the answer to each question is yes:

1. Does it start from what somebody at POP must know, decide or notice?
2. Does it read the whole situation, including who needs what and why, before it stores anything?
3. Do numbers, repeated text and useless names disappear by themselves, without a rule that names them?
4. Would it find "15 days budgeted, 21 needed" without being told to look?
5. Can we show, with real questions, that Oracle understands more than before?
6. Is it running by itself, and used by the answers, a week later?

## 6. Not known yet

- What Oracle should be built around instead of names. My reading: situations of work (an order, a sample, an approval, a request), with people, items and rules attached to them. Not tested.
- How much of the present pile is worth keeping. Reading everything again would cost about $700 to $1,200, before matching and describing.
- What staff would really ask. Only about 16 different recent questions have been seen.
- How the map treats POP's own master lists, what the answer step understands about the asker, which results nobody uses, and how each of the 58 instructions compares with the purpose. The chat named under problem 12 is checking these.
