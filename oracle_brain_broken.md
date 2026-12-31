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
2. A new cause goes into section 2 under the next free number, wherever it stands; numbers never change; more proof goes under the problem it belongs to; a fault that follows from a listed cause goes into section 3.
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

**Second wording, same day.** On 84 passages never used before, bare numbers fell from 98 to 6, and none of 52 staff questions lost an answer. It still left out 104 of 469 useful names, against 27 between two runs of today's reader, and list choices did not fall (53 against 45). Giving "Metric" a meaning that follows from the purpose helped: 346 useful names kept instead of 306, of 430 at the reading step. So the missing purpose is a cause, but a better instruction alone is not the cure. (Chat "Oracle pays for useless names (#3070)", December 30.)

## 2. The core problems

### A. What it reads for

**1. Oracle does not know its job. Proven.**
The purpose is written in [AGENTS.md section 0](AGENTS.md), for the people and AIs who build Oracle. It is missing from the three instructions behind the most work: read, match, describe. Numbers, file names, half sentences and drop-down choices become things for the same reason. 40% of all things were seen exactly once.

*How it got this far. Proven, except the last sentence.* The reader was written on October 28 as a stand-in for an outside labelling service, so its instruction copied that service's job: label the passage and list the names. On December 1 that service was removed and the stand-in became the main reader ([1da86e1c](https://github.com/u2giants/theoracle/commit/1da86e1c)). Its instruction has not changed since then. Readers were chosen by how many names they found (96% against 61% in [November](evals/bakeoffs/pm-intake-2026-11/2026-11-19-pm-intake-flat-extraction.md)), and a second look asked whether a name was right, not whether anybody needs it. So a reader that lists everything scores best, and the tests could not show this fault.

*It is not only the reader. Counted.* 40 of the 57 instruction files never say what POP is or does; some are small checks that may not need it. Among them are nearly all the steps that build the map: read, find facts in documents, match, describe, compare statements, sort by department, find processes, write reports. The steps that talk to people mostly do say it: answers, interviews, meetings. So Oracle sounds as if it knows POP, while the map under it was built by steps that do not. (Chat "Oracle pays for useless names (#3070)", December 30.)

**2. Nobody defined what Oracle must know. Partly proven.**
No list says "to run licensing, Oracle must know these things". So no step can say "this is not my job" or "this is still missing". Everything is equally worth reading, matching and paying for. The carried-over list of kinds is proven; that this lets the noise in is my reading.

**3. It reads passages, not situations. Proven in the code; the effect is my reading.**
Work at POP happens in situations: a sample is late, a buyer wants a change, an approval is waiting. A situation runs across emails, chats, tasks and system records for weeks. Oracle reads about 400 words at a time and stores separate statements. A conversation is stored as one whole version, so one new reply makes Oracle read the whole thread again. The map has no single place for "this sample, what was asked, by whom, what it waits for, how it ended". Oracle can trace an item through the systems, but that runs beside the map and does not shape it.

Processes show the same. Each document adds its steps to whatever process carries the same name, so the story of one job and the way the work is always done end up in one pile. One such process had grown to 122 steps, and a later step then judged it to be a single case. That later step ([flow_understanding.py](apps/brain/brain/flow_understanding.py)) has to work out from the pile what it was about; its own notes speak of one sample request that became a 500-step "process". (Chat "Task 9: process steps from documents (#520, #2263)", December 30.)

Reading by passage also misses what matters. In a blind test on 99 passages, Oracle found 125 of 224 real decisions (56%), and 100 of the 153 it stored were fully right (65%). (Chat "Late samples and decisions, task 10", December 30, [results](https://github.com/u2giants/theoracle/pull/3003).)

A stricter instruction alone does not cure this. In a blind test on 120 unused passages, 67% of the decisions were fully right with the old instruction, 66% with a much stricter one, and 77% with the old one plus a check of the name and subject in code. The target is 90% ([#3045](https://github.com/u2giants/theoracle/pull/3045)). (Chat "Task 10: late samples and the nightly sheet copy", December 31.)

The number that joins one piece of work together is in the text, but it is not used to join it. For 12 samples drawn by chance, one item number appears in 27 to 101 sources each, mostly mail and chats. The item trace uses that number only on system records, task titles and order lines, and reads no messages. Proven in the code and for these 12. (Chat "Plan the test of an Oracle that follows the work", December 31, [#3109](https://github.com/u2giants/theoracle/issues/3109).)

**4. "Who is asking, and why" was built, run once and forgotten. Proven.**
On December 17 Albert said the system must understand "who is asking the question and for their job why do they need this information". That day a step was built for exactly this. It ran once, for 26 minutes, over 155 requests, and was marked live. Nothing starts it by itself, and no reading, matching, report or answer step uses its results. Oracle holds 103,000 conversations. One part does live on: the learned job of each person, which some steps see.

The same happened to Albert's own example: 3D sampling is budgeted at 15 days and takes 21, so suggest changing the stage. The step that compares planned with actual time also has to be started by hand. Its 27 findings of December 17 appear on no page and in no answer.

*Correction, December 31.* The 27 findings do not cover the sampling example: none is about sampling. A separate, later tool ([late_samples.py](apps/brain/brain/late_samples.py)) does compare each sampling step with its allowed days, every day, and answers can use it. It was built by hand for this one stage; no general version for every stage was found. The "who is asking" step is also built around one conversation: its results have no field for an item, order or task, so running it on everything would still not give the story of one job. (Chat "Plan the test of an Oracle that follows the work", December 31.)

**18. It does not sort before it reads. The set-up is proven; the effect is my reading.**
Albert, December 30: three simple questions should be answered by decision models (small models that only choose an answer): does this contain personal, health, time-off or pay content, yes or no; is it about the operations of a wholesale importing company (sales, production, sourcing, logistics, design, licensing), yes or no; and which data domain does each piece belong to, by multiple choice. Oracle does parts of this, with the wrong tool or at the wrong moment:

| Question | Today |
| --- | --- |
| Is it private? | Files: a decision model (D1.3 Ultra), about 2 cents a day. Emails, chats and ClickUp: a normal model (Muse Ember) reads every line, about $3 a day |
| Is it about the work? | New conversations: a normal model (GPT-6 Luna) chooses one of four groups. Each passage: a decision model labels it, but only "chatter" is skipped. A passage is never asked whether it is about POP's operations |
| Which domain? | A decision model (D1.3 Ultra) does choose up to 3 of 13 business areas for each passage. But this runs after the names were read and matched, so all the expensive work is already done |

*Update, December 31.* Since this morning's release a decision model (D1.3 Ultra) looks first at emails, chats, ClickUp and reports. Muse Ember reads what is not clearly free of private talk, and one in ten of the clear answers as a check. (Chat "Test decision models on three costly Oracle jobs".)

So the sorting does not steer the reading: a licensing passage and a freight passage get the same instruction, and neither is told what matters in its area. The areas serve later steps, such as answers, reports and decisions. (Chat "Coordinate theoracle handoff tasks", December 30.)

Machine-made mail comes in through the same door as people's mail. In one group of 1,500 hidden emails, 332 (22%) were error logs, booking notices, calendar replies or automatic meeting recaps. That is one group, not a sample of all mail. (Chat "Task 3: hidden emails come back (#2271, #2395)", December 31.)

Two warnings for the cure. The business area of a passage depends on how the question is asked: asked together with another question instead of alone, it changed for 175 of 382 passages. So the areas need clear definitions first. And a filter in front of a step that should not do the work saves about nothing; only the check for private talk gained ([record](evals/bakeoffs/2026-12-30-decision-model-about-the-work.md)). (Chat "Test decision models on three costly Oracle jobs", December 31.)

**20. No step learns from the next one what was worth doing. The counts are proven; that this keeps the noise alive is my reading.**
Each step takes everything the step before it made and passes everything on. Nothing travels back: not from facts to names, and not from answers to reading.

- Facts are found before names are matched and described, but those two steps do not look at them. In a sample, 41% of the paid matching calls and 44% of the descriptions were for names about which Oracle had recorded no fact.
- Since December 14, all 8,845 pieces of evidence kept for answers were passages, points or a report. None was an entry for a thing, although matching and describing those entries is the largest cost. *Against:* entries do go into an answer as background, the record does not show which ones, and only about 16 different questions were asked in the part I read.
- No step gets a sign that something was never used, so the useless and the vital are kept up with the same effort.

(Chat "Oracle pays for useless names (#3070)", December 30.)

Nor does the paying step know what a later step may use. A large file that no answer may show still had all its names matched: 189 of 604 names in one day's sample. That case is repaired ([#3037](https://github.com/u2giants/theoracle/pull/3037)); the missing link between the steps is not. (Chat "Task 6: AI spending and the held jobs", December 31.)

**38. It reads every passage as if it knew nothing yet. The set-up is proven; that it causes the faults named here is my reading.**
The steps that read are not told what Oracle already knows about the matter. So they cannot say "I know this already", "this is new" or "this changes what we knew". Every sighting becomes one more finding, and later steps must work out from the pile what was one thing.

- The step that finds decisions gets the passage and nothing else ([decisions.py](apps/brain/brain/extract/decisions.py)); the step that lists names works the same way ([flat.py](apps/brain/brain/extract/flat.py)).
- Of 45,582 stored decisions, 22,442 were copies of 14 wordings, which are 6 rules, from 1,843 conversations. Oracle read the same notice thousands of times and never noticed that it knew it. The repair ([#3178](https://github.com/u2giants/theoracle/pull/3178), [#3228](https://github.com/u2giants/theoracle/pull/3228)) recognizes approved wordings only.
- For links the missing part was built: a block with the links already known ([relations.py](apps/brain/brain/extract/relations.py), `_prior_map_contexts`). It was off by default and held back for an [audit](docs/verification/context-layer-step-3-3-bitemporal.md); no later record of that audit was found, and the live setting was not read.

It would explain the endless comparisons (problem 6) and the same step stored twice (section 3). *Against:* a reader that is shown what is known may repeat old beliefs. That is why the block was held back. (Chat "Task 10: late samples and the nightly sheet copy", December 31.)

### B. What it makes of it

**5. The links say almost nothing. Proven.**
91% of the 2.1 million links are one catch-all kind, "applies to". The links that would show how work flows are rare: hand-offs 0.6%, order of steps 0.5%, causes 0.08%. When 200 catch-all links were checked on December 2, **90% showed no real relationship at all** ([record](docs/verification/context-layer-relation-quality.md)). The conclusion then was that re-labelling could not help. The machine kept making them, and there are now more than 20 times as many.

**6. It has no sense of how things move on. Partly proven.**
An order that was "waiting" on Monday and "shipped" on Friday is normal life. Oracle stores two loose statements and compares them. Of 339,000 stored comparisons, 97% say "changed over time" and about 0.05% are true contradictions. The search compares each statement about a name with every other one and never ends ([#3004](https://github.com/u2giants/theoracle/issues/3004)).
*Correction, same day:* the 97% is mostly a shortcut, not a finding. Two statements with different dates get this label without anyone judging the content ([code](apps/brain/brain/contradictions.py)), so the 0.05% is not a real rate either.

The exact count: of 338,698 stored comparisons, 330,230 are "changed over time" and 73 are open disagreements between statements. The first kind is set by date alone, without reading (see "It does not keep who said a thing, and when"), so a real disagreement between two dates is never noticed. (Chat "Task 8: name linking after the release (#768)", December 30.)

Two more counts: in the scan of December 31, 15,047 of 15,347 compared pairs (98%) got "changed over time", and 3 real conflicts came out. And a cost sheet that contradicts POP's own records (problem 35) was filed the same way: 618 of its 624 comparisons say "changed over time", none says conflict. (Chats "Task 8: name linking after the release (#768)" and "Task 9: process steps from documents (#520, #2263)", December 31.)

**7. It cannot tell the rule from the noise. Partly proven.**
99.9% of the sources are marked "what people do" and 0.07% "how it should be done". Without the wanted way, Oracle can rarely say that something is going wrong. Answers are told to put rules first, but the map itself is mostly volume.

**8. It sets routine work aside, though the patterns are in it. The setting is proven; the effect is my reading.**
46% of conversations are marked routine: searchable, but kept out of the map, because one order does not explain how the company operates. One order does not. Two hundred do: late stages, repeated rejections and wrong hand-offs show up only when routine work is counted. The system records that could be counted (146,000 dated events) feed separate tools instead.

**9. The big picture is a summary of the pile. Partly proven.**
Reports are written about groups of things that a formula puts together, and the groups shift at every build, so nearly every report is rewritten even where nothing new was learned. In a check on December 25, 83 of 357 findings cited no document that mentions what they are about ([#2448](https://github.com/u2giants/theoracle/issues/2448)). Oracle has made 301 recommendations; all are still marked "proposed".

The groups are mostly not topics. 269 of the 302 stored topics hold exactly 150 names, the most a group may have, because they are slices of much larger groups. The names in one topic are hardly closer in meaning to each other than a random mix from the same departments (0.692 against 0.666, where 1 means the same). Two builds in a row on December 30 were compared for 20 topics: 13 overlapped even their closest older topic by 15% or less, though nearly all their names (at least 146 of 150) were already in some topic of the build before. So the same names are dealt out again and written up again. These counts are measured. Not proven: that the slicing is what moves the names; no build was replayed. (Chat "Oracle pays for useless names (#3070)", December 30.)

Update, December 31, 2026: the slicing does move the names, but it is not the whole cause.

- From made-up data: the real slicing and matching code kept every topic when the input was the same. With 1.25% more names it kept only 57% to 77% of the topics, in groups of 5,000 to 60,000 names.
- From the live map: it had grown by 1.2% between two builds. Of the 349 topics stored after the second build, 299 were created during that build, which ended at 7:44 AM EST. That is a larger loss than in the test, so something else adds to it. The grouping step before the slicing and the choice of 24 topics per department are not measured.
- Also live: a topic that keeps its identity is written again when one of its names is only counted again, a number the report writer never sees. In a sample of 20 older topics, 13 of the 14 large ones had such names.
- Still not done: a replay of a build on saved live input.

The correction is [#3254](https://github.com/u2giants/theoracle/issues/3254). (Chat "Task 6: AI spending and the held jobs", December 31.)

A report also cannot say what it rests on. Its source list holds everything its writer was shown, including summaries that rest on thousands of emails: a median of 8,364 sources for a topic report and about 47,000 for a department. So when one private line is cut from one email, 119 to 201 reports are taken off view and read again. One cut that removed no old line still held 119 reports. (Chat "Fix Oracle blank reports (#1921)", measured December 29 and 30, [#3085](https://github.com/u2giants/theoracle/issues/3085).)

**13. It does not keep who said a thing, and when. The design and the counts are proven; how many comparisons came out wrong is not measured.**
The original messages are stored with their sender and time. The reading step does not use them as its unit: it cuts a conversation into passages, and a passage records only the sender and time of its first message. The conversation as a whole gets one date, the day it began ([ingest.py](apps/brain/brain/intake/ingest.py), `day=started`). Every statement found in it inherits that day.

- In a sample of 467 email and ClickUp conversations, 34% ran longer than a week, and those held 71% of the messages. An answer given in week six counts as said in week one.
- The step that compares statements calls a pair "changed over time" as soon as these two days differ, without weighing the words (only a rule against a practice is excepted; `_changed_over_time` in [contradictions.py](apps/brain/brain/contradictions.py)). So the 97% in problem 6 is mostly this rule at work, not something Oracle noticed. The order of the two statements can also be wrong.
- Answers prefer recent sources by the same day, so a long conversation that is still active counts as old.
- Emails repeat older emails, and some carry a log of dated notes for months. Before the repair, 54% of 237 traced decisions were dated more than a day too late, and 35% of 365 quotes had the wrong name stored with their passage ([#2764](https://github.com/u2giants/theoracle/issues/2764)).

The repairs so far work out the sender and time afterwards, for decisions only, or hide a name that may be wrong. Without a true order of who said what, Oracle cannot see how long something waited or on whom. (Chat "Task 1: right speaker on decisions (#2764, #2042)", December 30.)

In a blind grade of 153 decisions, 15 of the 83 with a named decider had the wrong one, mostly the sender of a notice or somebody passing on another person's decision. One sentence of the sample notice is stored under 86 different deciders. (Chat "Late samples and decisions, task 10", December 30, [results](https://github.com/u2giants/theoracle/pull/3003).)

*What the repair of December 31 does not reach.* The sender and time of each message are now stored for 81,337 conversations. Only quotes in answers, the source page and the sorting by department use them. The step that compares statements and the preference for recent sources still use the one day of the whole conversation. Proven in the code. And even one message is not one voice: 184 of 423 decision quotes (43%) stand in forwarded text or dated notes, where the sender is often not the person who said it. Oracle has no place for "said by one, passed on by another" ([#3159](https://github.com/u2giants/theoracle/issues/3159)). (Chat "Task 1: right speaker on decisions (#2764, #2042)", December 31.)

*Update, December 31.* 81,349 conversations are filled now, 114 are left empty. Staff see little of it: for email, Teams and private ClickUp the privacy step removes sender, quote and title before an answer is shown. (Chat "Task 1: right speaker on decisions (#2764, #2042)".)

**34. It takes its own conclusions as evidence, so one mistake speaks for the next. The design and the counts are proven; that earlier mistakes caused later ones is my reading.**
To decide whether a name belongs to a thing, the matching step is shown that thing's name and description, both written by Oracle, and quotes that Oracle itself put there ([resolve.py](apps/brain/brain/resolve/resolve.py), `match_question`). It is not told so, and nothing outside Oracle is asked. After one wrong match the wrong text is part of the thing and argues for the next one.

- A toy chest and an outdoor mat were one product. The stored reason: the thing's own text "explicitly lists" the other item code. That text came from a list that named both ([#3235](https://github.com/u2giants/theoracle/issues/3235)).
- 320 product entries hold two or more item codes that POP's own item list knows as separate items. In 224 cases an item code that was joined later became the title of the entry.
- How sure the matcher was is used once and thrown away; only yes or no and a reason are stored. A narrow guess and a certain match look the same afterwards, so nobody can check the weakest first.

Problem 19 says Oracle does not look again, and problem 22 that it has no outside record to check against. This is the loop between them: with more reading, an error gets stronger. Reports that rest on summaries (problem 9) have the same shape. *Against:* since December 31 a rule stops this for full item codes, and an earlier one for customer numbers. Each covers one kind of thing. (Chats "Task 7: double names and misplaced first names" and "Task 8: name linking after the release (#768)", December 31.)

**35. It takes a true quote for a true fact, and an old copy for the record. Proven for the files below; how common it is has not been measured.**
A quote proves that somebody wrote a thing. Oracle treats that as proof that the thing is so. No step was found that lays a whole document beside POP's records and concludes that it is unreliable, out of date or only a proposal.

- *Wrong.* One cost sheet had its item codes against the wrong products. Of the 84 codes that could be compared with other records, 82 disagree, so the proof was already in Oracle. The sheet still made 236 links in use. A person found it by following a few odd descriptions.
- *Old.* An item list of October 2024 differs from ColdLion's present merch group codes for all 60 items sampled. No part of the brain reads the present codes, so the old list is the clearest source Oracle has.
- *Undecided.* A file with 1,124 proposed changes has an empty "Final decision" for every one. Nothing marks its rows as undecided.
- *Copied.* A licensing list of November 12 holds the same approval dates as the live grid (all 300 dates of 215 items sampled). Nothing notes which system a file came from, or for which day it was true.

The rules that prefer one source over another judge the channel, not the content: an order export sent by email counts as email ([scoring.py](apps/brain/brain/scoring.py), `rule_matches_source`). *Against:* no saved answer, insight or decision was found to rest on the wrong cost sheet, and a live question about merch groups brought no old codes, though that search was incomplete. (Chats "Task 9: process steps from documents (#520, #2263)" and "Task 4: files in emails and Teams (#2047, #2586)", December 31, [#2586](https://github.com/u2giants/theoracle/issues/2586).)

**39. It has no place for the limits of a statement. The design and the counts are proven; the wider effect is my reading.**
A link stores two names, a kind, a free sentence and a quote, with dates and a mark for rule, practice or report. It has no field for the condition under which it holds, for whom, or whether it was only proposed (`cmap.relation`). Those stay inside the sentence, so every later step that rewords the sentence can lose them, and only a comparison of words can notice.

- In one day (from 12:45 AM EST on December 30), 344 of 788 reworded answer sentences (44%) were counted as losing a limit: mostly a condition, a name, a number or who said it ([#3142](https://github.com/u2giants/theoracle/issues/3142)). These are sentences already picked for rewording, not all sentences, and the check also counts some harmless ones.
- The check can only match words. On 274 saved rewordings the stricter version refused 135 and the looser one 103, and nearly all the extra refusals were right sentences ([record](evals/bakeoffs/2026-12-26-rewrite-keeps-limits.md)).

Two statements that are both true under different conditions then look like a change or a disagreement, and a proposal can be passed on as a decision (my reading). (Chat "Task 11: judge the 18 held automatic fixes", December 31.)

*A limit, December 31.* This is true for links, not for decisions. A decision has its own fields for condition, reason and result, and 78% of the decisions that are not copies of a notice hold a condition. So the place can be built, and one part of Oracle has it. (Chat "Task 10: late samples and the nightly sheet copy".)

### C. How it learns, and how we build it

**10. Nobody measures whether it is right, and it hardly learns. Proven.**

- No approved test questions exist: 0 of 83. The last official self-test was on November 12: 0.49 of 1, against a target of 0.6.
- In a test on December 28, answers with the whole map covered 63% of the expected points, and without it 56%. That gap may be chance ([record](evals/bakeoffs/2026-12-28-fresh-search.md)). Matching and describing names cost $44 and $30 on the last two full days.
- What it learned from people so far: 8 corrections, 1 lesson about people, no comments on answers. Feedback lands in six separate places ([#2648](https://github.com/u2giants/theoracle/issues/2648)).
- It wrote about 163,000 questions for staff by itself. 99% were thrown away.

Part of this is deliberate: staff review comes last, by Albert's order. It still means that everything above was built without knowing whether it helps.

Nor can anyone tell whether Oracle found something out or was told it. The figure of 15 days planned and 21 needed stands in POP's rule library, which Oracle reads. It could pass question 4 of section 5 by repeating it. My reading, not tested with a live question. (Chat "Plan the test of an Oracle that follows the work", December 31.)

*The model that was chosen and tested is not always the one that answers.* One refused request moves a whole kind of work to another model, and it stays there until a person clears it ([route_guard.py](apps/brain/brain/route_guard.py)). Three such moves are active: links from messages and the `resolve` step (names) since December 16, pictures since December 18, after one or two refusals each. All 2,057 calls that compared statements on December 30 went to the replacement model. The owner gets one alert and the daily cost record names the model, but tests do not look at it: twice on December 31 a chat built or tested for the model that no longer answers ([#3210](https://github.com/u2giants/theoracle/pull/3210), [#3257](https://github.com/u2giants/theoracle/pull/3257)). Proven. Moving only the refused text, and keeping with each judgement the model that made it, would be the cure (a reading). (Chat "Company brain architecture review", December 31.)

*Copies of one model differ too, December 31.* On hard pairs of names, 8-bit copies of a model were right in 60 of 80 cases and 4-bit copies in 41 of 80 ([record](evals/bakeoffs/2026-12-30-ember-deepseek-1214.md)), and the daily cost record does not name the seller. Partly proven: harm in the live map is not shown, the sellers got different pairs, and it is repaired for this model ([#3083](https://github.com/u2giants/theoracle/pull/3083)). (Chat "Overspending Oracle job misunderstanding, issues 3070 and 3071", December 31.)

*A stricter check has a price that nobody sees.* Five new lines of instruction for the check of reworded sentences went in without a measurement. Tested later, 14 wrong sentences passed with them against 17 without, but 240 of 278 were judged right against 246. The gaps are small and may be chance. (Chat "Task 11: judge the 18 held automatic fixes", December 31.)

**11. We build the way Oracle thinks: collect first, patch later. The counts are proven; the judgment is mine.**

- Of 1,932 changes since October 27, 933 are named fixes and 260 new features.
- Numbers alone were patched twice before anyone asked why they were things.
- There are now 58 separate AI instructions. Many only check or repair what an earlier one did.
- "Done" meant the code was merged, its tests passed and it ran once. Problem 4 shows what that is worth.
- This coordinator did it too: "build reports nightly" and "pay only for names with a fact" were passed on as repairs.

The automatic fixer works the same way: it answers one review remark at a time and does not know why the code was as it was. Of ten doubtful fixes looked at again, four had to be put back in whole or in part ([#3050](https://github.com/u2giants/theoracle/issues/3050)). They were picked because they looked doubtful, so this is not a rate for all fixes. (Chat "Task 11: judge the 18 held automatic fixes", December 31.)

**12. The reviews asked "does it match the plan?", never "does it serve the purpose?" The review is proven; that this is why it was missed is a reading.**
Albert asked how three very smart models could miss something so simple. The one review found of the reading step, by one Opus session on October 28, checked the code against the plan and answered about two minutes after the request ([#245](https://github.com/u2giants/theoracle/issues/245)). The plan had already fixed the list of kinds as "Locked". No review of that original plan by the two other models was found; both reviewed later plans built on it. (Chat "Overspending Oracle job misunderstanding, issues 3070 and 3071", December 30.)

**16. Oracle was built with a place for POP's own words, and that place is empty. Proven; the effect on reading is a reading.**
Oracle has a word list, and a step that gives matching approved terms to the AI. On December 30 the list held 29 drafts and no approved term, so that step had nothing to give (`cmap.business_term`; `canonical_terms` in `apps/brain/brain/constitution.py`). Oracle drafted those terms itself from messages, and they wait for an approval that nothing asks for. Meanwhile POP's own page of standard terms was already copied in every 6 hours, but only as one more document to search.

Even a full list would reach 4 of the 58 instructions: two for answers, one for interviews and one for recommendations. Reading, matching, describing and reports never see it. So Oracle names POP's things in an AI's general English. It called a licensor's concept approval a "go-ahead", a word staff do not use for it, also in questions meant for staff ([shared-db#8064](https://github.com/popcre/shared-db/issues/8064)). That it also makes two names of one thing for this reason is likely, but not tested.

[#3043](https://github.com/u2giants/theoracle/pull/3043), not live yet, fills the list from POP's page and adds reports. It does not reach reading, matching or describing. (Chat "Make The Oracle use the company glossary", December 30.)

*Update, December 31.* #3043 is live since 12:43 AM EST. The list now holds 90 approved terms from POP's page and 19 of Oracle's own drafts, so the place is no longer empty. What remains: reading, matching and describing still do not see the list, and Oracle still cannot learn POP's words from use, because its drafts wait for an approval that nothing asks for. (Chat "Make The Oracle use the company glossary".)

### D. Found in the second search (December 30, code and live counts; chat "Overspending Oracle job misunderstanding, issues 3070 and 3071")

**22. It guesses who and what things are, although POP's records already say so. Proven.**
A "thing" has a kind, a name and a description, but no field for the item number, customer code or employee record it stands for. So a match can never be checked, only guessed better. Oracle holds 21,457 "customers", 16,838 "licensors" and 105,413 "products"; the orders it reads name 29 customer codes. One of POP's largest customers is two things with the same name, seen 87,812 and 45,716 times. The records of orders, tasks and licensing are read, but none of their roughly 200,000 event entries points to a thing in the map. The table meant to load master lists is empty. Kinds are off as well: a licensed character is a "Licensor", beside the company that owns it.
*Against:* emails also name people and companies on no list, and most mentions belong to a few well-known names.
*More proof, for people:* most mail says exactly who somebody is, because one address belongs to one person. Oracle keeps that list: 4,564 people and mailboxes by address. Only 9 of them lead to a person in the map, and the step that matches names ([resolve.py](apps/brain/brain/resolve/resolve.py)) never looks at it. Five people checked by hand on December 30 stand in the map twice, and each time both entries hold the same address. *(Task 7: double names and misplaced first names, December 30, 2026)*

*A limit, December 31.* An address says who wrote a mail, not who is meant by a first name inside it. For two of the four mixed first names the address was known, and still only 70 and 77% of the mentions were that person. So the address list cures the sender, not the bare first name. (Chat "Task 7: double names and misplaced first names".)

*More proof, for products and customers.* 349 item codes had been joined to the entry of another item; 30 read at random against DesignFlow were all different items. DesignFlow's list of 13,176 item codes takes 0.3 seconds to read, and other steps of the brain already read that table, but until December 31 matching never looked at it. Matching also knows only "same" or "not the same". POP's records know "same company, separate customers": the stores, the website and the marketplace of one retailer are three customers in ColdLion. They had run into each other and were separated by hand. How many others have this is not counted. (Chats "Task 7: double names and misplaced first names", "Task 8: name linking after the release (#768)" and "Gemini Decision 2 matches names in Oracle", December 31.)

**23. Daily work has no proper place in it. Proven; this explains problem 5.**
The kinds of links have nothing for a request, a promise, an event or a state. So the [message instruction](apps/brain/brain/prompts/relations_messages.md) orders requests, questions, proposals and status updates to be filed under "applies to". The [list of links](apps/brain/brain/prompts/relations_types.txt) says that the same link is "never for general relevance". The empty links are made on purpose.

There is also no shared meaning of "started", "finished" and "late": six tools each have their own, so a new question about time tends to become another tool. The separate definitions are proven in the code. (Chat "Plan the test of an Oracle that follows the work", December 31.)

*More proof, December 31: the asker is left out by instruction.* The message instruction gives the reader the list of people "to know who is asking whom and why", and then has requests linked from the subject of the work, not from the person. Of 11,562 facts from messages on December 30, 27 (0.2%) link a person or role to another, and 21% have one at either end. *Against:* the sentence kept with a fact may still name who asked. (Chat "Overspending Oracle job misunderstanding, issues 3070 and 3071", December 31.)

**24. Rules, records and talk are kept apart. Proven in the code; the effect is my reading.**
POP's rule library and the order records are stored outside the map, so the steps that find facts, links and work processes never see them. Some records reach the insights as summaries, and an answer can put all three side by side. But no background step lays the rule beside what really happened, so Oracle does not notice by itself that "the rule says X and we do Y".

**25. It counts only what somebody wrote as knowledge. Proven in the code; how much is lost is not measured.**
Every fact needs an exact quote. Nobody writes "sampling really takes 21 days", and silence, repetition and delay have no quote. In an answer, a process step or link that Oracle put together from many sources carries no source to cite, and a sentence without a citation is normally cut. So the joined-up picture can steer an answer but not support it.
*Against:* the quote rule stops invention and must stay. Calculated figures can be cited. What is missing is a second, clearly labelled kind of evidence: "worked out from these records".

**26. It does not know who is asking, or why. Proven.**
The asker's identity decides what they may see, not what they need. No step asks which decision hangs on the question. A coordinator and the owner get the same search, sorted by department and trigger words. The widest questions, such as "where do our hand-offs break", never load the links or process steps; they summarize summaries. This is problem 4 on the answering side.

**27. A correction adds a document; the wrong belief stays. Proven in the code.**
When a staff correction is accepted, its text becomes one more document of high authority. The wrong fact is not withdrawn, and accepting the correction removes the "disputed" mark from it. The step that asks *why* Oracle got it wrong, and rereads similar cases, covers only people and exchanges, and nothing starts it. No correction has gone down this path yet.
*Against:* an administrator's separate "mark wrong" does last.

A corrected name is not kept as a fact about the thing either, but as pairs of spellings that must not meet. Keeping one product apart from a licensor took 51 such pairs. A new spelling is on no pair, so the same mistake can come back; no such return has been seen yet. (Chat "Gemini Decision 2 matches names in Oracle", December 31, [#3208](https://github.com/u2giants/theoracle/pull/3208).)

**28. It cannot tell "nobody knows" from "I did not find it". Proven.**
A real gap, a failed search and a sentence that failed a check are all stored as "could not answer", and the reader is told to ask a manager. Oracle keeps a list of known gaps, but the answer step does not read it.

**29. What is repeated counts as important. Proven in the code; the effect is my reading.**
Links and top problems are ranked largely by how many sources mention them. That suits separate documents. With mail, a standing notice rises and a rare, costly mistake sinks. No ranking asks what something costs, delays or who it hurts.

More proof, from decisions: half of the 45,403 active ones (22,632) are copies of 11 standing notices, most of them lines of one notice about samples. One sentence is stored 12,475 times. All 45,403 come from about 6,250 different texts. The count of exceptions given to answers leaves out copies inside one conversation, but counts the same notice again in another. (Chat "Late samples and decisions, task 10", December 30, [#768](https://github.com/u2giants/theoracle/issues/768).)

*Recounted December 31:* the "11 standing notices" are 14 wordings that make up 6 rules, 22,442 of 45,582 decisions. Descriptions follow the same pattern: a name is described again when it was seen more often, not when something new was learned. About 49,000 of the 79,137 descriptions of December 28 were rewrites (estimate from a sample). (Chats "Task 10: late samples and the nightly sheet copy" and "Task 6: AI spending and the held jobs".)

*The big picture is chosen by volume too, December 31.* Each department gets reports on only its 24 topics with the most sources. The stored topics hold about 33,300 of some 552,700 names (6%). What is outside is not marked as left out, neither in the report nor for its writer. That something important is among it is my reading; much of it is noise. (Chat "Task 6: AI spending and the held jobs".)

**30. Its knowledge hangs on copies of the text, not on the message. Proven.**
One new reply makes the whole conversation a new document, which is read again. A change can rebuild the whole map, then the groups and the reports. One private line cut from one email makes Oracle check 119 to 201 reports again, because each report lists thousands of sources ([#3085](https://github.com/u2giants/theoracle/issues/3085)).
This is the cause behind the January 10 limit in section 3.

*More proof, December 31.*

- Oracle does not know that a sentence quoted in a reply is the same sentence. In the check for private lines, one sentence was marked private 3 times and left standing 11 times in the same conversation ([#3247](https://github.com/u2giants/theoracle/pull/3247), merged December 31).
- One email in three mailboxes is first three texts. Of 1,720 emails that were hidden because their copies were not identical, 804 (47%) passed as the same email when compared again ([#2271](https://github.com/u2giants/theoracle/issues/2271)).
- Closing two spreadsheets in the normal way would have emptied 156 reports, the company report among them. None of these cites either file.
- When a new reply replaces a conversation, the descriptions of all names in it are cleared. Of 28 cleared descriptions with recorded sources, 27 rested only on documents that are still open ([#3029](https://github.com/u2giants/theoracle/issues/3029)).

(Chats of tasks 2, 3, 9 and 6 under "Coordinate theoracle handoff tasks".)

**36. It does not know what is missing. Proven for ClickUp and for hidden emails; that it holds for other sources is my reading.**
A hole looks the same as "there is nothing". A collection counts as good when it ends without an error; no step compares what Oracle holds with what the source holds. And when Oracle leaves something out itself, the reason is often not kept and nothing looks again.

- One full ClickUp collection on December 2 stopped too early and was taken as complete. On December 30, 7,927 of 22,625 tasks (35%) were missing, all created from 2018 to 2022 ([#2555](https://github.com/u2giants/theoracle/issues/2555)). Oracle already held the status history of 9,229 tasks without a task record. The two were never laid side by side.
- Of the 1,720 hidden emails above, 1,218 carry the reason "unknown". For 439 nobody can rule out any more that a person deleted them, so they must stay hidden.
- People found these holes. No alarm did.

Problem 28 is about the answer. Here the material never arrived or was put aside, so even a perfect search would say "not found". It weakens everything that rests on counting or on silence: trends over years, "how often", "nobody replied". Problem 2 is its sister: there is no list of what Oracle must know, and none of what it should hold. *Against:* the ClickUp Docs reading now reports when it is late. That notices a stop, not a hole. (Chats "Task 5: older ClickUp tasks (#2555)" and "Task 3: hidden emails come back (#2271, #2395)", December 31.)

*A hole it makes itself.* When private lines are cut, nothing is left in the text to say so. The cut is on record (`cmap.source.private_cut`), but no step that reads facts or writes answers looks at it, so the rest looks complete: "nobody replied", "no number was given". One instruction does it right, the one for promises in meetings, which says that some replies are missing. The missing notice is proven in the code; no wrong conclusion from it is known. (Chat "Task 2: private talk out, lost numbers back", December 31.)

**31. It waits to be asked. Proven.**
Insights, gaps and recommendations fill pages. The answer step does not read them, and no step decides who must know something now. Contacting staff is on hold by Albert's order; that does not explain why the owner is not told either.

**32. Tests and later plans never questioned the base. Proven.**

- The message step passed in November as 98% correct, because its links were quoted correctly. Ten days later 90% of a sample of the vague links showed no real relationship. The test measured the wrong thing.
- The plan was written for "hundreds of documents". Mail, chats and spreadsheets came later. The later plans added parts and kept the base.

**How these fit together (my reading).** Oracle has no backbone. The real things (items, customers, orders, people), what happened to them, and what the rules expect are each stored somewhere. None is the frame that new information attaches to, so names and volume took that place.

### E. How it runs

**17. The heavy upkeep and the live answers share one machine, and upkeep starts from the whole pile. The set-up is proven; that it is why searches are lost is my reading.**
Questions and all background work run in one program on one server, against one database with 2 GB of memory of its own for about 121 GB of data (December 26). The background work does not start from what changed: each report build reads all links and mentions again to see which reports to keep (about 17 GB a build, 9.5 GB after the change of December 30), and name matching loads 535,000 name fingerprints. On December 30, with both running, the program went from 1 GB of memory after a restart to 12 GB within 20 minutes ([#2901](https://github.com/u2giants/theoracle/issues/2901)).

*Sharper, December 31.* The 17 GB (now 9.5) is one step of a build. Estimated from one window of 77 minutes, a whole build reads about 52 GB, and the largest repeat reader is another step: the check for withdrawn and expired facts after every name run and map build, about 200 GB a day. [#3245](https://github.com/u2giants/theoracle/pull/3245) reduces it; the effect is not measured yet. (Chat "Fix Oracle search timeouts (#1920)".)

Search then does its work at question time: who may see a passage, whether it was withdrawn and whether a newer version replaced it are checked match by match. Its cost therefore depends on how much matches and on what is still in memory. One exact word lookup took 0.1 to 0.4 seconds with the data in memory, on words with up to about 20,000 matching passages. Read for the first time it took 0.3 seconds at 1,244 matches, 9.6 at 20,292 and over 30 at 96,548, against a limit of 8. The four searches lost in one run on December 30 were all this lookup running out of time ([#1920](https://github.com/u2giants/theoracle/issues/1920)).

So the slow answers in section 3 have a second cause besides the size of the pile. Making background work pause or take smaller steps, as #1920 did, can move the collision but not remove it (my reading; the last of those changes is not measured yet). (Chat for #1920, December 30.)

More proof that upkeep starts from the whole pile: in the two days to December 30, 1:15 PM EST, the steps after reading (map, departments, reports, contradictions, recommendations) kept their one worker busy for about 2,370 of 2,880 minutes. Ten report builds took two hours each on average. Fifteen contradiction scans took 717 minutes, and the last four found 3 to 5 conflicts each ([#3004](https://github.com/u2giants/theoracle/issues/3004)). A step waited up to six hours for its turn. (Chat "Task 8: name linking after the release (#768)", December 30.)

**14. A spreadsheet is read as if it were a letter. The counts are proven; the effect is my reading.**
A sheet of orders is data: its meaning is in the columns, the totals and the change since last week. Oracle turns it into text, cuts it into passages and asks of each which names are in it, as it does with an email. It keeps no table it can add up: the reader that could turn rows into records exists, but no sheet has ever been set up for it.

- 84 large workbooks hold 355,686 passages, about a quarter of all stored text, and roughly 2.6 million of the 11.3 million times a name was seen (estimate).
- 241 saved answers rest on 962 facts. None comes from these files.
- One weekly report gave 848 "decisions" with only 13 different titles: rows of a list, taken for choices somebody made.

The repairs so far (read a sample of the rows, store equal rows once) make this cheaper. They do not make Oracle understand a sheet. (Chat "Task 4: files in emails and Teams", December 30, [#2586](https://github.com/u2giants/theoracle/issues/2586).)

*Wider than spreadsheets.* A ClickUp task is a record too, with a status, people, a due date and fields. Oracle writes them out as lines of text and reads that as prose ([clickup.py](apps/brain/brain/intake/clickup.py)); the status history is stored apart. And one table can take over a day: on December 29 two spreadsheets caused 54% of the names asked about in matching (327 of 604 in a sample). (Chats "Task 5: older ClickUp tasks (#2555)" and "Task 6: AI spending and the held jobs", December 31.)

**15. What Oracle learns about reading does not reach what it has already read. Proven for one spreadsheet; that it holds for reading in general is my reading.**
A better rule applies from the next file on. Each stored reading does note which instructions produced it, but the old names go only when the same file is read again, and somebody has to start that. Since December 24 a model reads only a sample of a long sheet. One order export was read the day before: today's rule skips 9,197 of its 9,217 passages, yet 120,777 old name sightings from those passages are still in the map. No relation, decision or finding rests on them. So the map is a mix of every rule Oracle ever had, and new reading instructions (#3070) would improve only what comes in later, unless the old reading is dealt with too. (Chat "Task 4: files in emails and Teams", counted December 30, [#2586](https://github.com/u2giants/theoracle/issues/2586).)

The same holds for what Oracle concludes. A stored disagreement or loop does not record which version of the rules made it, and almost no step judges it again (the exception is links that allow only one target, [bitemporal.py](apps/brain/brain/resolve/bitemporal.py)). It goes only when its source is withdrawn, a person corrects it, or somebody writes a one-time clean-up by hand (such as [139](apps/brain/brain/sql/139_false_disagreements.sql)). Under today's rules about 109 of 348 stored loops would not be written ([#2857](https://github.com/u2giants/theoracle/issues/2857)), yet they stay open, as do 281 questions for staff that came from loops. Proven in the code and by count for these findings. (Chat "Task 8: name linking after the release (#768)", December 30.)

*Update, December 31.* Stored loops are now judged again at each full scan; the first run closed 130 loops and 134 questions to staff. The 338,000 stored comparisons are still not judged again. Oracle also has no general way to take one reading back: removing the names of an old spreadsheet needed a job of its own, with a saved copy, an undo and four extra tables ([#3185](https://github.com/u2giants/theoracle/pull/3185)). (Chats "Task 8: name linking after the release (#768)" and "Task 4: files in emails and Teams (#2047, #2586)".)

**19. It decides once, at first sight, for the whole company, and does not look again. Proven.**
The first decision about a spelling becomes the rule for every later message ([resolve.py](apps/brain/brain/resolve/resolve.py), rules 1 and 2). A bare first name went to the first person found with it, and then followed that person everywhere, also in a message that names someone else with that first name in full. The count of December 26 found 183 such first names with 98,949 mentions in the wrong place, and 101 things that stand in the map twice. What Oracle learns later changes nothing by itself: the count ([repair.py](apps/brain/brain/resolve/repair.py)) and the repair are started by hand, a few names at a time. So the map does not get more right as it reads more; an early mistake grows with it. *(Task 7, December 30, 2026)*

*Correction, December 31.* "98,949 mentions in the wrong place" says too much. That is the number the count would move; about 7,700 of them are unclear, and in a newer count the largest cases read were one person standing in the map twice. How many mentions are really on the wrong person is not measured. (Chat "Task 7: double names and misplaced first names", which wrote the first text.)

*More proof, December 31.* Ten bare first names were drawn at random, one passage per document. Six stood for one person. Four stood for several: of 170 documents, only 70 to 83% for each name were the main person, the rest colleagues, buyers and suppliers' staff ([#520](https://github.com/u2giants/theoracle/issues/520#issuecomment-8260127980)). The conversation often knows better: where exactly one person with that first name takes part (75 documents), the result always agreed with the reading. *Against:* one AI read short excerpts, and many documents are replies in the same threads. (Chats "Task 7: double names and misplaced first names" and "Task 8: name linking after the release (#768)".)

*It cannot even store the better answer. Proven.* The list of learned spellings allows one owner for each spelling and kind (the key of `cmap.entity_alias`), so "it depends on who is talking" has no place, and a known spelling is no longer judged by the message around it. A better matching model does not change that. One bare first name has 49,472 mentions on one person; in 950 of its 1,480 documents somebody else with that first name is written in full. One customer's web address, learned once from a product link, took about 3,700 mentions to the wrong entry. (Chats "Task 7: double names and misplaced first names" and "Gemini Decision 2 matches names in Oracle", December 31.)

*Sometimes a second look is impossible.* When Oracle takes a number for a password, it removes it from the stored message and keeps no original. In 267 emails, 3,860 places, largely item and order numbers, had to be fetched again from the mailboxes. The cut for private talk does this right: it leaves the message alone and makes a cut version. (Chat "Task 2: private talk out, lost numbers back", December 31.)

Whole conversations are also judged once, on arrival. In a sample, today's filter dropped 23 of 166 business conversations, an estimated 1,600 in all, and nothing looks at them again ([record](evals/bakeoffs/2026-12-30-decision-model-about-the-work.md)). (Chat "Test decision models on three costly Oracle jobs", December 31.)

**21. Oracle mixes many documents into one text and cannot say which words came from which. Proven in the code; the size is an estimate.**
A fact keeps its quote and source. The texts people read are mixed from many documents, and that link gets lost. Most descriptions of names list no documents at all. Process steps and reports list theirs, but not which words came from which (for reports, see problem 9). Three consequences:

- About 330,000 of the descriptions (estimated from a 2% sample) have no record of the documents behind them. The record exists only since December 26. So nobody can say whether such a text is still true, or what must go when a document is withdrawn.
- Forgetting one document takes a separate rule for each of dozens of tables ([source_text.py](apps/brain/brain/source_text.py)). A document that skips those steps leaves its words behind, and 2,556 process steps take theirs from documents that have been withdrawn.
- Each page and answer has to check for itself whether a text may be shown. Five places that give out descriptions did not check what the text was written from; that was repaired in the code on December 30 ([#2263](https://github.com/u2giants/theoracle/issues/2263)).

(Chat "Task 9: process steps from documents (#520, #2263)", December 30.)

**33. Nothing decides which work matters most. The set-up and the counts are proven; the effect is my reading.**
Background work is one list of jobs per lane, taken mostly by age ([worker.py](apps/brain/brain/worker.py), `ORDER BY created_at`). A few kinds go first by a fixed rule. No job says what it is for, who waits for it or what it is worth, so a run over rare names and a repair of a known error stand in the same line.

- On December 30 a repair of four double names, 16 seconds of work, waited 50 minutes behind two ordinary name runs.
- When work does not fit the money or the time, a person sets it aside by hand: 9,896 jobs that look for decisions are put off until January 31, all for the same reason and none judged by what it might hold.
- 598,000 rare names from email wait to be linked. Setting them aside is deliberate, but the number only grows (552,556 on December 26), and nothing asks which of them anyone needs.
- Large jobs are easily broken off. In the week to December 30, 13 of 40 report builds and 28 of 170 name runs needed more than one try. The release of an improvement is one cause. A build keeps the reports it has written, but reads all links again.

This is problem 2 on the running side: without a list of what Oracle must know, no job can be more important than another. (Chat "Company brain architecture review", December 30.)

Oracle also cannot say what its effort was for. Cost is kept by day, step and model, not by document, question or purpose. December 25 cost $233 against a usual $45, and it took a search by hand to find that left-over old files were the reason. (Chat "Task 6: AI spending and the held jobs", December 31.)

**37. It is built as if the pile will one day be finished. Proven for linking and the search for contradictions; that it shapes the whole brain is my reading.**
The steps stand in a row: link the names, then compare, group and report. Each step was made to follow a finished one before it. Mail never stops, so "finished" never comes. The later steps wait, or work on a map that is half done.

- The full search for contradictions waited until linking had nothing to do. In 23 hourly checks over a day that never happened, with 600,632 names waiting ([#3207](https://github.com/u2giants/theoracle/issues/3207)). The repair starts it by the clock. That treats the sign, not the cause.
- That search does not finish either: the scan of December 31 left 71,919 pairs for the next run, and three scans the day before left about 26,000 to 27,000 each.

No step can say "I know enough about this matter to conclude". Problem 17 is about load and problem 33 about which work goes first; this is about when Oracle may think a thing is settled. (Chat "Task 8: name linking after the release (#768)", December 31.)

### F. How it thinks: what it does with its own doubts, questions and conclusions

Found by asking every chat that works on the brain, December 31, on Albert's order: "see if any of them found any more foundational problems with the core logic of the Brain and how it thinks". Gathered and checked by chat "Company brain architecture review"; each problem names the chats it came from.

**What joins most of these nine (my reading).** Oracle keeps *statements*. It keeps almost nothing of its own *thinking*: what it is unsure of, what it wanted to find out, what it concluded last month, what turned out wrong, how a matter ended. Somebody who runs a company works mostly with those. A better reader or a better model would not add them, because there is no place to put them.

**40. It has no place for doubt. The design and the counts are proven; that one missing idea lies behind them is my reading.**
Whatever Oracle meets must become a decision at once: this person or a new one, same or not, yes or no. "I am not sure, and this would settle it" has no place. So doubt disappears, and every later step sees only certainty.

- The step that matches names is told: "If unsure, return null". That is the same answer as "none of these" ([resolve_judge.md](apps/brain/brain/prompts/resolve_judge.md)). The model does say how sure it is. The code uses that once, as a cut-off, and drops it: `cmap.resolve_decision` stores yes or no, a reason and a time.
- One bare first name has 49,472 mentions on one person. A careful rule that may say "undecided" leaves 95 of 170 sample documents of four such names undecided ([#520](https://github.com/u2giants/theoracle/issues/520)).
- A name run once made an entry for "one person or the other", as if it were one person.
- *A question that could not be asked can count as answered.* When the check of a report fails or its money is used up, the line is cut or the report blanked, as if it had been judged ([private_reports.py](apps/brain/brain/intake/private_reports.py), [#3285](https://github.com/u2giants/theoracle/issues/3285)). How often is not counted.

Problem 19 is about deciding too early, and problem 28 about the answer. Here a second look would not help either, because nothing says where to look. *Against:* links keep a certainty, an answer can say that it could not verify something, and for private text hiding is the safe choice on purpose. (Chats "Coordinate theoracle handoff tasks", "Fix Oracle blank reports (#1921)" and "Task 7: double names and misplaced first names", December 31.)

**41. It does not pursue its own questions. The design and the counts are proven; that this keeps it from learning is my reading.**
Whoever wants to understand a company keeps a list of what they do not know yet, and works on it. Oracle throws its list away and thinks up a new one.

- Since October 30 it wrote 166,879 questions of all kinds: 166,150 are dismissed, 701 open, 28 answered (December 31, 12:13 PM EST).
- When the report of an area is written again, its waiting questions are dropped and the writer invents new ones ([communities.py](apps/brain/brain/graph/communities.py), `_refresh_open_questions`). The writer is not shown the old ones. In a sample of 24 new questions, 13 had been asked in the build before, in other words.
- No question keeps what was tried or found on the way to an answer, nor why it was dismissed.
- One open matter becomes several questions, because a disagreement is stored as a pair of sentences. Three questions written within a minute on December 31 are about one point: which of two approvals comes first. Nothing stands for the point itself, so the proof for each side is never weighed together.

*Against:* some questions are dropped because a check finds them answered or unimportant, and since the reason is not stored, nobody can say how many. Staff are not contacted, by Albert's order, so few answers are expected; that does not explain the throwing away. (Chats "Oracle pays for useless names (#3070)" and "Make The Oracle use the company glossary", December 31.)

**42. It does not remember what it thought before. Proven for the topic, department and company reports; that it holds beyond them is my reading.**
A new report replaces the old one. Its writer is not told that there was an earlier report and is not asked what changed ([community_report.md](apps/brain/brain/prompts/community_report.md)). Older reports are deleted after a build or two, except a few that something still points to (`prune_old_versions`). Only 4 of the 229 topics with a text are older than 3 days.

So Oracle cannot say "last month I thought approvals were the bottleneck, now it is sampling, and this is why". It has no opinion that grows; it forms a fresh one at each build. Steadier groups (problem 9) would make a comparison possible, but would not make one. *Against:* single statements are kept with their dates. (Chat "Task 6: AI spending and the held jobs", December 31.)

**43. It never learns how things turned out. The design and the counts are proven; the effect is my reading.**
A decision is stored as it stood in the passage where it was made. No step asks later whether it was carried out, changed or dropped, or whether it worked.

- Of 50,606 stored decisions (copies of notices included), none is marked replaced or reverted. Only an administrator can set that, by hand ([decisions.py](apps/brain/brain/api/decisions.py)).
- 6,200 (12%) hold a result, and that comes from the same passage.
- *It does not notice when a decision is overturned.* No step was found that lays a new decision beside an earlier one on the same matter, so nothing says which one is in force. A mark set by hand stays with that copy of the text: a new reply stores the same decision again as active (shown by a test in [#3210](https://github.com/u2giants/theoracle/pull/3210)).
- It does the same with its own advice: all 302 recommendations still stand as "proposed" (problem 9).
- *It knows who decided and does not use it.* 63% of the decisions have a decider, but the step that writes answers is not given that field, so it cannot weigh whether the person had the authority, or say whom to ask ([#3259](https://github.com/u2giants/theoracle/issues/3259)). Albert decided on December 31 that answers may name who said something, unless it blames somebody (Q246). The stored decider is not safe yet (problem 13).

Without this, Oracle can offer a choice as an example although it failed, and cannot learn which choices work. *Against:* single decisions are switched off in answers today, so nobody has been misled yet, and for many decisions nobody ever writes down the result. (Chats "Task 10: late samples and the nightly sheet copy", "Task 1: right speaker on decisions (#2764, #2042)" and "Overspending Oracle job misunderstanding, issues 3070 and 3071", December 31.)

**44. It adds statements up without checking that they are about the same thing. Proven for the order of steps; that it holds for other conclusions is my reading.**
Three sentences can each be right and their sum still wrong, because they speak of different moments or different acts.

- Oracle had stored 371 "loops": A before B, B before C, C before A. New rules closed 130. A model that read the sentences of the other 241 found no disagreement in 228. Of the 13 left, a chat read 5 as real, 5 as wrong and 3 as unclear. So about 5 of 371 were real, and they had put hundreds of questions to staff in line ([#2857](https://github.com/u2giants/theoracle/issues/2857)).
- Many mix-ups come from one name for two moments (samples made, photographed, sent) or two acts (shipping samples, shipping goods). This is problem 23 at work.

Problem 34 is about one mistake that supports the next; here every part can be right. *Against:* since [#3257](https://github.com/u2giants/theoracle/pull/3257), merged but not live yet, the sentences are read before a loop is stored, and many of the 371 were simply one bad link. (Chat "Task 8: name linking after the release (#768)", December 31.)

**45. It counts one event told twice as two witnesses. The double storage is proven; that it made a conclusion wrong is my reading.**
Oracle judges a message by the way it came in and does not recognize the same message when it arrives another way.

- Of 1,488 stored Teams notice emails, 1,162 repeat a Teams message already in use. 319 of 362 reports rested on at least one such notice.
- A judgment does not cross over. About 78 notices repeat a message whose conversation Oracle had left out as not about business; its opening was open again through the email.

Links and problems are ranked by how many sources mention them (problem 29), so a thing that is reported automatically looks better proven than one that somebody wrote once. Problem 30 is about copies of a text and what they cost. *Against:* a notice holds at most 136 characters, and [#3284](https://github.com/u2giants/theoracle/pull/3284) stops new ones from chats. That closes one way in; nothing recognizes an event in general. (Chat "Task 3: hidden emails come back (#2271, #2395)", December 31.)

**46. It takes a name to mean the same thing forever. The design is proven; the effect is my reading.**
A learned spelling has one owner for each kind, with no "from" and no "until" (`cmap.entity_alias`). The step that matches names uses no date. But codes, job titles and short names get new meanings: POP's merch group codes were rebuilt, so the same code on an older paper can mean something else, and all 60 items sampled in one older list carry the old codes ([#2586](https://github.com/u2giants/theoracle/issues/2586)). Oracle cannot say "this meant X until then".

Tying names to POP's own records (problem 22) would not cure this by itself: today's list would give an old paper the new meaning. *Against:* links do carry dates, most names never change meaning, and no wrong match from this cause has been counted. (Chat "Task 4: files in emails and Teams (#2047, #2586)", December 31.)

**47. It can add, but it cannot unlearn. The cases are proven; the one cause is my reading.**
This joins the storage side of problems 15, 19, 21 and 27: there is a general way to take back a whole document, and none to take back a belief.

- Every kind of mistake needs its own tool, with its own saved copy and undo. In two days at least five were built: for names from spreadsheets ([#3185](https://github.com/u2giants/theoracle/pull/3185)), a wrong join ([#3208](https://github.com/u2giants/theoracle/pull/3208)), mixed products ([#3275](https://github.com/u2giants/theoracle/pull/3275)), picture codes ([#3291](https://github.com/u2giants/theoracle/pull/3291)) and copied decisions ([#3228](https://github.com/u2giants/theoracle/pull/3228)).
- *A rejection belongs to one copy, not to the content.* A file closed because it was wrong stays closed, but the same file on a new message is opened and read as new (shown in a test, December 31, [#2586](https://github.com/u2giants/theoracle/issues/2586)).
- *It cannot say what a reading mistake touched.* From December 21 to 25 at least 838 conversations were read in groups in which the list of people could be another conversation's. The question that was sent is not stored. So it took a search by time stamps to find them, and for none of their roughly 10,050 facts can anybody tell which list was used ([#3273](https://github.com/u2giants/theoracle/issues/3273)).
- *It cannot tell tidying up from taking back.* When somebody deletes an email, what rests on it goes, whether they meant "this is wrong" or were only cleaning up. One deleted notice took 81 reports off view. Nobody has counted which is meant more often. Respecting a deletion is a deliberate privacy choice.

*Against:* an administrator's "mark wrong" on a single fact does last. (Chats "Coordinate theoracle handoff tasks", "Task 9: process steps from documents (#520, #2263)", "Task 3: hidden emails come back (#2271, #2395)" and "Company brain architecture review", December 31.)

**48. One reading is a sample, but it keeps it as the full truth. The variation is proven; that it distorts later steps is my reading.**
An AI that reads the same text twice does not find the same things. Oracle reads once and treats the result as all there is.

- 250 unchanged stretches of 51 conversations were read again on December 30, with the same model for each step. 5,363 of 24,544 names (22%) and 791 of 4,661 quotes behind facts (17%) did not come back.
- When a new version of a conversation is read, the second reading takes the place of the first and nobody compares them. So facts leave the map although nothing changed at POP.

Nothing marks a finding as seen once or seen every time, so this is also a doubt that gets lost (problem 40). Reusing an answer ([#3085](https://github.com/u2giants/theoracle/issues/3085)) stops the changing, but keeps whichever reading came first. *Against:* most does repeat, some names only changed their spelling or kind, and the step for facts was given different names the second time, so the 17% is not pure chance. Counted by one helper, not recounted. (Chat "Overspending Oracle job misunderstanding, issues 3070 and 3071", December 31.)

## 3. Known faults that are only symptoms

Repairing these can save money or trouble. None of it makes Oracle understand more. The right-hand column is my reading.

| Symptom | Comes from problem |
| --- | --- |
| Bare numbers, file names and list choices become things | 1, 2 |
| About $24 of $45 spent on five kinds of work on December 29 bought nothing | 1, 2, 3, 9 |
| 64% of the passages read that day were text it had already read: a new reply makes the whole thread new ([#3085](https://github.com/u2giants/theoracle/issues/3085)) | 3 |
| Reports were rebuilt five times that day and checked for private words again each time | 9, 30 |
| About two thirds of the private-talk checks on December 29 (8,400 of 12,562) read text already marked private, to see whether a report still tells it | 9, 30 |
| 57% of the text in the message checks that could be rebuilt had been read before | 3, 30 |
| The search for contradictions never ends | 6 |
| Decisions dated weeks late, or stored under the name of another person ([#2764](https://github.com/u2giants/theoracle/issues/2764)) | 13 |
| Double names, wrong first names, wrong joins | 1, 3, 22, 19 |
| Loops in the order of steps: 17 of 20 longer ones read by hand were wrong links; of all 371 stored by December 31 about 5 were real ([#2857](https://github.com/u2giants/theoracle/issues/2857)) | 5, 23, 44 |
| Slow answers (about 72 seconds), and 17 of 40 lost part of their search | the size of the pile: 1, 2, 5; and 17 |
| The same step stored twice in one process, and the repairs that join them | 3 |
| 251 picture codes stored as names, and 2,268 web addresses stored as companies | 1, 3 |
| One product entry holds several real items ([#3235](https://github.com/u2giants/theoracle/issues/3235)) | 22, 34 |
| Which AI model matches names (Q215) | 1, 2: many of these names should not exist |

**One symptom has a date.** The checks for private talk share a limit of $30 a month. At today's pace January needs $80 to $100, so the money runs out about January 10. New conversations then wait unread and reports held for a check stay hidden. This needs a decision before then, whatever happens to the causes.

*Update, December 31.* That was the pace before this morning's release, which puts a cheaper decision model first. A new January figure is due on January 1. (Chat "Test decision models on three costly Oracle jobs".)

## 4. What works and must be kept

- Every fact keeps its exact quote and source.
- Email, chats, ClickUp, files and system records do arrive, in English and Chinese. (Not all of ClickUp yet: see problem 36.)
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

- What Oracle should be built around instead of names. My reading: situations of work (an order, a sample, an approval, a request), with people, items and rules attached to them, and tied to POP's own records from the start (problem 22). Not tested. One small example points that way: "Why do our samples come late?" is answered by a part built around the situation. It joins the system dates of each sample batch and uses mail only where a date or reason is missing. It gives 254 of 386 batches late in a year, with a main cause for 222. It was built by hand for one question, and it neither uses the map nor feeds it. (Chat "Late samples and decisions, task 10", December 30, [#2197](https://github.com/u2giants/theoracle/issues/2197).)
- How much of the present pile is worth keeping. Reading everything again would cost about $700 to $1,200, before matching and describing.
- What staff would really ask. Only about 16 different recent questions have been seen.
- How often a true, joined-up sentence is cut from an answer for want of a quote (problem 25).
