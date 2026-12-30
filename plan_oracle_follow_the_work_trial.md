---
summary: "Plan and $25 limit for a one-time blind test of an Oracle that follows pieces of work from start to finish, beside the live one."
kind: plan
status: open
read-when: building, running or judging the follow-the-work trial (#3109), or deciding whether Oracle should be built around pieces of work instead of names
---

# Test an Oracle that follows pieces of work

Written December 30, 2026 (EST) for Albert Hazan. Issue [#3109](https://github.com/u2giants/theoracle/issues/3109). Decision: Albert, Q223 "A", [D-follow-the-work-trial](DECISIONS.md). Why: [oracle_brain_broken.md](oracle_brain_broken.md), problems 3, 4 and 8.

## STATUS

| Step | State |
| --- | --- |
| Plan | Written |
| Albert's OK to spend at most $25 | Waiting. **Nothing may be built or run before it** |
| Build, practice on 12 pieces, seal | Not started |
| Run, judge, show Albert both sets of answers | Not started |

## In short

We take 60 finished pieces of work. For each, the trial finds every message, task, file and system record that belongs to it and writes one record of what happened. Then 40 questions go to Oracle as it is today and to the trial. Judges who do not know which is which mark the answers. Albert sees both sets.

It runs beside the live Oracle. It writes nothing to the live database, needs no release, changes nothing staff use, and contacts no staff.

**Purpose (AGENTS.md section 0):** find out whether understanding the situation, not the names in it, makes Oracle answer like an experienced colleague and see patterns by itself.

## What exists already, checked in the code and live counts on December 30

| Part | What it really does | Use in the trial |
| --- | --- | --- |
| Learned job of each person (`cmap.party`, [parties.py](apps/brain/brain/resolve/parties.py)) | Role, side and responsibilities of about 4,600 senders and recipients, learned from their messages | Reuse as it is |
| "Who is asking, and why" ([exchanges.py](apps/brain/brain/resolve/exchanges.py)) | Reads one conversation at a time, first 14,000 characters shared among its messages. Keeps goal, reason, outcome and what waits, with quotes. 155 rows from one run. It does not know which item or sample a request is about, or join two conversations | Reuse the questions and the sender rules. Change the unit from a conversation to a piece of work |
| Planned against actual time ([understanding.py](apps/brain/brain/resolve/understanding.py), `stage_timing`) | Started by hand. Of its 27 findings one comes from DesignFlow's plan (PPS Approval), 8 from ClickUp due dates and 18 from waits in messages. **None is about sampling, so it does not hold the 15 against 21 days** | Do not reuse the findings |
| Dated system events (`cmap.process_event`) | About 146,000 events from ClickUp, DesignFlow licensing and orders. An event has an object number but no request, reason or wait | Reuse as the backbone of dates |
| Item trace ([item_trace.py](apps/brain/brain/item_trace.py)) | Joins tasks, licensing, order lines and shipments by the item number on the record. No model. Reads no messages | Reuse as the starting point |
| Late samples ([late_samples.py](apps/brain/brain/late_samples.py)) | The nearest thing to this idea. Per sample it compares planned and real days per step and reads mail for missing dates and a reason | Reuse the dates and stage days. It is also the rival to beat (section 7) |
| Business areas and relevance | A decision model (D1.3 Ultra) picks up to 3 areas for each passage, after the expensive reading. New conversations get one of four groups from GPT-6 Luna | Same decision model, but **before** the reading |

`item_journey.py` describes the usual path by matching words in stored processes. It does not follow a real item and is not used.

## 1. One record of a piece of work

A **piece of work** is one job somebody needed done, from the first request to the end. For samples it is a batch: items of one licensor approved and photographed on the same days.

| Field | Content |
| --- | --- |
| What it is | Kind, item numbers, licensor, customer, factory, order: taken from system records, never guessed from a name |
| Requests, in order | Who asked whom, for what, and when. The asker is the writer of that message, not of the whole conversation |
| Why | What the asker was trying to get done, and why their job needed it. Marked "worked out" unless written |
| Who had to act | The person whose job it is, and whether that was the person asked |
| Waits | What it waited for, on whom, from when until when |
| Time | For each step: planned days, real days, and the source of both |
| Changes | What changed on the way, who asked for it, what had to be done again |
| End | Approved, delivered, dropped or replaced: when, and decided by whom |
| Not known | Every field with no evidence. "Not known" is a proper answer |

Every line has one of three labels: **said** (exact quote, writer, time, source), **recorded** (system, record number, date) or **worked out** (which lines it follows from). Code checks that each quote stands in its source and calculates all days. The model never does either. A line that fails is removed and counted.

## 2. Finding and joining what belongs together

1. **Start from the system record.** Item number, licensing submission, ClickUp task and order line are joined by the numbers on them.
2. **Collect candidates.** Messages and files that carry one of those numbers, then the rest of their conversations. Then messages without a number: same people, same licensor or customer, same product words, from 30 days before the first event to 30 days after the last. At most 100 conversations for a piece.
3. **Sort first, with a decision model.** For each message: is it personal, health, time-off or pay content? Is it about POP's operations? Which business area? Does it belong to this piece? Private lines already cut stay cut, and anything not clearly free of private content is left out.
4. **Read once, whole.** A normal model gets all that remains of one piece in time order, with the job of each person, and writes the record.

One message may belong to several pieces. From a list or spreadsheet only the matching row and the headings are used. Repeated older mail inside a reply counts once, under its original writer.

**Text that belongs to no piece** stays where it is and is counted under one label: a general rule or notice, another piece of work, private, or no use for the work. It never becomes a "thing". We read 50 such texts, drawn by chance, to see what this design would lose.

**Known difficulty:** in 12 samples drawn by chance, one item number appeared in 27 to 101 different sources, mostly lists and long mail threads. Joining is the hardest part, so it has its own limit in section 5.

## 3. The 60 pieces

| Kind | Finished means | Available | Taken |
| --- | --- | --- | --- |
| Samples | Concept approved since September 1, and sample photos received | 191 batches, 102 of them late | 24 |
| Licensor approvals | Concept submitted since July 1, and pre-production approval recorded | 270, 83 with revisions | 24 |
| Buyer approvals and changes | ClickUp task that was with the buyer in 2026 and moved on | 45 | 12 |

- **Drawn by chance.** The rule, the lists and the seed are written on #3109 before anyone opens a piece. The draw keeps the real share of late samples and of revisions. One item can be in one kind only.
- **No swapping.** A piece with few messages, a bad join or a poor record stays in and counts.
- **12 are for practice** (5, 5 and 2). Instructions may be improved on these only. Then instructions and code are sealed (the questions already are), and the other **48** are run.
- For patterns, dates alone are also collected for all 430 sample batches of the past year. That needs no model.

Limits of the set: mail reaches back to March 2026, and Teams chats are thin before September. ClickUp shows few licensing steps after March 2026, so DesignFlow is the source for approvals. Unfinished work is not tested.

## 4. The questions and the judging

40 questions, the same words to each version, two runs each:

| Group | Number | Examples (shape only) |
| --- | --- | --- |
| One piece of work | 20, on 20 sealed pieces drawn by chance | Who asked for this, and why did they need it? What did it wait for longest, and on whom? How long did it take against the plan? What was changed, and who asked? |
| Single facts, where today's Oracle may well be better | 4 | On what day was this approved? |
| Several pieces | 8 | Which of these samples waited for us, and which for the factory? |
| Patterns | 4 | **"Which of our planned times no longer match what really happens, and what should we change?"** Where does work wait longest? What do we do twice, and why? Which step most often makes work late? |
| No answer in the records | 4 | The right reply is "not known" |

**The 15 and 21 days.** The question does not say "sampling" or "3D". Before any question is asked, the trial must also list its five most important findings by itself. The records do contain the pattern: where the plan gives the factory 15 days, 18 batches (24 items) took 24 days in the middle case, and 13 of the 18 ran over. Counted by item it is 22 days in the middle case. No record says "3D"; these are planters, watering cans, lap desks and similar.

*Trap:* Albert's example is written in POP's rule library, and Oracle reads that library. Repeating "15 and 21" from there scores **nothing**. Only figures calculated from the records count, with the number of batches.

**Three sets of answers:**

- **A. Oracle today**, through its normal way of answering, with everything it holds.
- **B. The trial**, from the records.
- **C. Control:** the same collected messages and dates as B, but no records. This shows whether the records help, or only the smaller, cleaner pile.

All three use the same model to write answers and the same check of each sentence.

**The answer key** is written first, from the original messages and system records, before anything is built, by an AI session that sees no version's records or answers. A second session checks it. Unclear points are removed before the run.

**Blind judging.** Answers are stripped of their style marks, shuffled and named X, Y and Z. Two judges from different companies mark each expected point as right, missing or wrong. Where they disagree, a third AI session decides without knowing the version. An AI session also reads at least 20 marks by hand. The versions are revealed only after all marks are stored. If today's Oracle gives no answer because a search ran out of time, a known fault ([#1920](https://github.com/u2giants/theoracle/issues/1920)), the question is asked once more. If it fails again, it is left out of the comparison for all three versions and reported separately. Nobody at POP is asked for anything. Albert gets the 40 questions with the answers of A and B side by side, on a private page.

## 5. Go on or stop: fixed before the test

**Go on** only if all six are true on the sealed pieces:

1. B covers at least **15 percentage points** more of the expected points than A, and is ahead in both runs. The 95% range of the difference stays above zero.
2. B covers at least **10 points** more than C.
3. B gives no more wrong statements than A.
4. B reports the outdated 15-day plan from the records in **both** runs, with the figures, and by itself among its first five findings.
5. Joining works: at least **85%** of the messages put in a piece belong there, and at least **80%** of those that belong were found. An AI session checks this by hand on 12 pieces.
6. B says "not known" on at least 3 of the 4 questions without an answer, in both runs, and no fewer than A.

| Result | What it means |
| --- | --- |
| All six | Propose the next step: the same for all new work of one kind, with a measured cost a month. Albert decides again |
| B beats A by 15, but not C by 10 (or the early stop in section 7) | Collecting by piece of work helps; writing records does not. Propose only the collecting and sorting |
| Point 5 fails | Stop. The pieces cannot be found reliably, whatever the answers look like |
| B is less than 15 points ahead of A, or gives more wrong statements | Stop, and say so in `oracle_brain_broken.md` |
| Only point 4 or 6 fails | Do not go on. Report the cause. A second test needs a new OK from Albert |

The limits do not move after the draw. The result is published on #3109 whatever it is.

## 6. The most it can cost: $25, once

Prices per million units of text (tokens) on December 30: D1.3 Ultra $0.042; Muse Ember 1.1 $0.07 in and $0.35 out; Claude Haiku 5.5 and GPT-6 Luna $0.10 in and $0.50 out.

| Work | Calculation, at its largest | Dollars |
| --- | --- | ---: |
| Sorting, D1.3 Ultra (decision model) | 60 pieces × 100 conversations × 4,000 tokens × 4 questions = 96 million | 4.03 |
| Reading and writing records, Muse Ember 1.1 | 60 pieces × 2 runs × (200,000 in + 30,000 out) | 2.94 |
| Practice on the 12 pieces | 5 more rounds, 60 readings | 1.47 |
| Answers of B and C, Claude Haiku 5.5 | 160 answers × (100,000 in + 10,000 out) = $2.40, plus $0.01 each for the sentence check | 4.00 |
| Answers of Oracle today | 80 answers, allowed $0.05 each | 4.00 |
| Two judges, Claude Haiku 5.5 and GPT-6 Luna | 240 answers × 2 × (15,000 in + 2,000 out) | 1.20 |
| **Together** | | **17.64** |
| Reserve for failed calls and longer texts | about 40% | 7.36 |
| **Limit** | | **25.00** |

The run keeps its own count and stops before the call that would pass $25. A stop is reported, never topped up. The $0.05 for today's Oracle is an allowance: on December 30 all answer writing, including 40 test answers, cost $1.00. Not included: the AI chats that build the test, write the key and settle disagreements, which are not billed to Oracle.

The reading and answering models are those Oracle uses now, so the test compares the design and not the models.

**Release owner's view, December 30:** $25 fits beside the present limits if it is spread out. Conditions, all accepted:

- Everything except the 80 live questions runs on the separate tests-only key, at most $6 a day, after one made-up call for each model. So neither the $30 a month for private-talk checks nor a daily stop of the live Oracle is touched.
- The 80 live questions run on Oracle's normal keys, at most 40 a day, one at a time, between 10 AM and 4 PM EST. Five go first to measure the real price. If 80 would cost more than $4, stop and report.
- All 80 come from one release. If a new release lands in between, that part starts again, within the same $25.
- No live question during a release or the hour after it, a report build, a search test or a paid batch. Ask the release owner on the day.
- The count checks the price **before** each call and includes failed and repeated calls.

**When and how long:** January 2, 2027 at the earliest, and only when the release owner writes "clear". The private-talk change goes first, because its money runs out about January 10. From "clear" the test takes about four to five days, because of the daily limits. The machine time is about five hours: roughly 100 minutes for 80 questions to the live Oracle, one after another, 90 minutes of reading, an hour of sorting, and the judging.

## 7. The strongest argument against this, and the smallest useful test

**Against:** most of the value may come from dates that are already in DesignFlow. The 15 against 24 days was found for this plan with one small database query and no model. Late samples already gives a main cause for most late batches the same way. If so, Oracle needs a few good calculations per kind of work, not a new brain. Two more points weigh against the idea:

- Real work has no clean edges. One mail can cover forty items, and one sample can serve two customers. A wrong join gives a convincing story that is false, which is worse than a loose fact.
- We choose the kinds of work. What fits no kind is lost, just as things that were not names are lost today.

The test can show each of these: C and the pattern question for the first, point 5 for the second, the 50 leftover texts for the third.

**The simplest version that still proves something:** only the 24 samples, versions B and C, the questions about samples and the pattern question, two runs, judged the same way. No question to today's Oracle. It costs at most $8 and about two days. It would show whether records add anything to plain dates and messages, but not whether the result beats today's Oracle, which is what Albert was promised. **Recommended: the full test, run in this order.** Samples go first. If B does not cover at least 5 points more than C on the samples, the other kinds are not run. Only today's Oracle then answers the sample questions, so Albert still sees both sets, and the rest of the money stays unspent.

## 8. Steps after Albert's OK

| Step | Done when |
| --- | --- |
| 1. Write the draw rule, seed and lists on #3109, then draw | The seed is posted before the draw; pieces are kept privately |
| 2. Write and check the questions and the answer key | Stored and sealed before anything is built |
| 3. Build the collecting, sorting and record steps as a separate tool with its own local file | Tests pass for: quote not in source, wrong writer, one mail in two pieces, unknown field, money limit reached |
| 4. Practice on 12 pieces, then seal instructions and code | Their fingerprint is posted on #3109 |
| 5. Samples first, B and C, judged blind | Checked against the early stop in section 7 |
| 6. The other pieces, then today's Oracle, then judging | All marks stored before versions are revealed |
| 7. Report | Result on #3109, record in `evals/bakeoffs/`, private page for Albert, answer to section 5 |

**Safety:** the live database is only read, through the port meant for scripts (6543), one small indexed query at a time, with no full reading of the mention, relation or entity tables. Only sources an ordinary employee's answer may use are read: no closed, hidden or private ones. This is checked again just before text goes to a model. Names, messages, pieces, key and answers stay in Dropbox `ai/oracle-private`, and the archive of the finished test in `ai/bake-offs/theoracle`, never here. Undoing the test means deleting its private folder.
