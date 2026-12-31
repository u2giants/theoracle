---
summary: "Plan and $25 limit for a one-time blind test of an Oracle that follows pieces of work from start to finish, beside the live one."
kind: plan
status: open
read-when: building, running or judging the follow-the-work trial (#3109), or deciding whether Oracle should be built around pieces of work instead of names
---

# Test an Oracle that follows pieces of work

Written December 30, 2026, changed December 31 (EST) for Albert Hazan. Issue [#3109](https://github.com/u2giants/theoracle/issues/3109). Decision: Albert, Q223 "A", [D-follow-the-work-trial](DECISIONS.md). Why: [oracle_brain_broken.md](oracle_brain_broken.md), problems 3, 4 and 8.

## STATUS

| Step | State |
| --- | --- |
| Plan | Written |
| Albert's OK to spend at most $25 | Yes, December 31, 1:19 PM EST (Q227), with a condition, made clearer at 1:23 PM EST: **a generative model may extract only if it wins a fair comparison with the models that have an extract function** |
| Extraction bake-off (section 2a) | Next. Sample, marks, models and pass mark fixed. The release owner cleared it from 5:00 PM EST on December 31 |
| Build, practice on 12 pieces, seal | Not started. Only if a model passes the bake-off, and not before January 2 |
| Run, judge, show Albert both sets of answers | Not started |

## In short

We take 60 finished pieces of work. For each, the trial finds every message, task, file and system record that belongs to it and writes one record of what happened. Then 40 questions go to Oracle as it is today and to the trial. Judges who do not know which is which mark the answers. Albert sees both sets.

**Albert's condition, December 31.** 1:19 PM EST: "yes. but if anything has to do with extracting information you may not use a generative LLM. you must first test scaledown.ai's extract model and other decision models that have an extract function." 1:23 PM EST: "Extraction: i didn't say no generative model does any. They have to be benchmarked against decision models. add ember 1.1, glm 5.3 flash, deepseek 1214, savant 1.5, hy4-flash, gpt-6 luna, and haiku 5.5, mistral 5 flash, and mistral 4 nano to the bake-off and /bake-off-log" So the records are built by code, decision models and the winner of the bake-off in section 2a. Until a model has won there, no generative model extracts anything in this test. If none passes, the numbers go to the coordinator before the test goes on.

It runs beside the live Oracle. It writes nothing to the live database, needs no release, changes nothing staff use, and contacts no staff.

**Purpose (AGENTS.md section 0):** find out whether understanding the situation, not the names in it, makes Oracle answer like an experienced colleague and see patterns by itself.

## What exists already, checked in the code and live counts on December 30

| Part | What it really does | Use in the trial |
| --- | --- | --- |
| Learned job of each person (`cmap.party`, [parties.py](apps/brain/brain/resolve/parties.py)) | Role, side and responsibilities of about 4,600 senders and recipients, learned from their messages by a generative model | **Not used**, because of Albert's condition. POP staff: role from the DesignFlow directory. Others: code by address, then a fixed choice (licensor, customer, factory, other) |
| "Who is asking, and why" ([exchanges.py](apps/brain/brain/resolve/exchanges.py)) | Reads one conversation at a time, first 14,000 characters shared among its messages. Keeps goal, reason, outcome and what waits, with quotes. 155 rows from one run. It does not know which item or sample a request is about, or join two conversations | Reuse the sender rules, not its results (a generative model made them). Change the unit from a conversation to a piece of work |
| Planned against actual time ([understanding.py](apps/brain/brain/resolve/understanding.py), `stage_timing`) | Started by hand. Of its 27 findings one comes from DesignFlow's plan (PPS Approval), 8 from ClickUp due dates and 18 from waits in messages. **None is about sampling, so it does not hold the 15 against 21 days** | Do not reuse the findings |
| Dated system events (`cmap.process_event`) | About 146,000 events from ClickUp, DesignFlow licensing and orders. An event has an object number but no request, reason or wait | Reuse as the backbone of dates |
| Item trace ([item_trace.py](apps/brain/brain/item_trace.py)) | Joins tasks, licensing, order lines and shipments by the item number on the record. No model. Reads no messages | Reuse as the starting point |
| Late samples ([late_samples.py](apps/brain/brain/late_samples.py)) | The nearest thing to this idea. Per sample it compares planned and real days per step and reads mail for missing dates and a reason | Reuse the stage days and the dates that stand in system records. Dates and reasons it read from mail with a generative model are left out. It is also the rival to beat (section 7) |
| Business areas and relevance | A decision model (D1.3 Ultra) picks up to 3 areas for each passage, after the expensive reading. New conversations get one of four groups from GPT-6 Luna | Same decision model, but **before** the reading |

`item_journey.py` describes the usual path by matching words in stored processes. It does not follow a real item and is not used.

## 1. One record of a piece of work

A **piece of work** is one job somebody needed done, from the first request to the end. For samples it is a batch: items of one licensor approved and photographed on the same days.

| Field | Content |
| --- | --- |
| What it is | Kind, item numbers, licensor, customer, factory, order: taken from system records, never guessed from a name |
| Requests, in order | Who asked whom, for what, and when. The asker is the writer of that message, not of the whole conversation. "For what" is the exact passage |
| Why | The passage that gives the reason. If none is written: the kind of reason, picked from a fixed list by a decision model and marked "worked out" |
| Who had to act | The person whose job it is, and whether that was the person asked |
| Waits | What it waited for, on whom, from when until when |
| Time | For each step: planned days, real days, and the source of both |
| Changes | What changed on the way, who asked for it, what had to be done again |
| End | Approved, delivered, dropped or replaced: when, and decided by whom |
| Not known | Every field with no evidence. "Not known" is a proper answer |

A record holds no text written by a model: only system data, exact passages, calculated days and fixed choices. The fixed choices (how it ended, whether the right person was asked) are made by a decision model after the extraction, from the passages found. Every line has one of three labels: **said** (exact quote, writer, time, source), **recorded** (system, record number, date) or **worked out** (which lines it follows from). Code checks that each quote stands in its source and calculates all days. No model does either. A line that fails is removed and counted.

## 2. Finding and joining what belongs together

1. **Start from the system record.** Item number, licensing submission, ClickUp task and order line are joined by the numbers on them.
2. **Collect candidates.** Messages and files that carry one of those numbers, then the rest of their conversations. Then messages without a number: same people, same licensor or customer, same product words, from 30 days before the first event to 30 days after the last. At most 100 conversations for a piece.
3. **Sort first, with a decision model.** For each message: is it personal, health, time-off or pay content? Is it about POP's operations? Which business area? Does it belong to this piece? Private lines already cut stay cut, and anything not clearly free of private content is left out.
4. **Extract, message by message.** Dates and stages come from system records by code wherever they exist; writer, receivers and time come from the message header. For the rest, a decision model says for each message whether it holds a request, a reason, a wait, a change, an end or a promised day. Only where it says yes does the extraction model mark the exact words. Code puts the passages in time order.

One message may belong to several pieces. From a list or spreadsheet only the matching row and the headings are used. Repeated older mail inside a reply counts once, under its original writer.

**Text that belongs to no piece** stays where it is and is counted under one label: a general rule or notice, another piece of work, private, or no use for the work. It never becomes a "thing". We read 50 such texts, drawn by chance, to see what this design would lose.

**Known difficulty:** in 12 samples drawn by chance, one item number appeared in 27 to 101 different sources, mostly lists and long mail threads. Joining is the hardest part, so it has its own limit in section 5.

## 2a. First: which model may extract

Every maker's documentation was read on December 31, and each model with a test key was called with made-up text.

| Model | Extract function | In the bake-off |
| --- | --- | --- |
| ScaleDown Extract | Yes, exact passages with positions | Yes. On December 31 its service answered the first calls with an internal error, on both routes; it is tried again until it answers |
| Drex Max Locate (Nace) | Yes, one kind of passage per call, at most 12 calls a minute | Yes |
| Liquid d1.2 | Yes | Yes |
| Clairic (Cloudflare) | Yes | Yes |
| Sage 2 (Levanto) | Yes | Yes |
| Decider v1.3 and Decider Flash v1.3 (Perplexity) | Yes ("locate"), free of charge | No: tried on made-up text only. The release owner allows no company text on free endpoints |
| Mercury Decide (Inception) | Yes, exact passages | No route: OpenRouter has no working endpoint, and no POP key for Inception was found |
| D1.3 Ultra (Liquid) | Yes at Liquid itself, not through OpenRouter | No route: no POP key for Liquid itself was found. Its sister d1.2 is tested |
| LingDT Decision (Ant Digital) | Yes | No: not on OpenRouter's list of hosts that keep no text |
| Schematron v2 (Inference.net) | Yes, but it writes the values out as text and gives no positions | No: a generative model that Albert did not name |
| Gemini Decision 2, SubQ Snap 1.3, Jev 1.16 | **No.** Yes/no, choice and score only (Jev also marks areas in pictures) | No |

**The nine generative models Albert named**, each on one fixed host:

| Model | Host | Thinking |
| --- | --- | --- |
| Muse Ember 1.1 | Google Vertex, through OpenRouter | low |
| GLM 5.3 Flash | Together, through OpenRouter | its default; low is ruled out for it (PR 2526) |
| DeepSeek V4.1 Flash 1214 | Together, through OpenRouter | low |
| SubQ Savant 1.5 | SubQ itself, POP's own key | low |
| Hy4-Flash | Featherless, through OpenRouter | off, as in earlier tests |
| GPT-6 Luna | OpenAI, through OpenRouter | low |
| Claude Haiku 5.5 | Google Vertex, through OpenRouter | low |
| Mistral 5 Flash | Mistral, through OpenRouter | low |
| "Mistral 4 Nano" | No model of this name was found in OpenRouter's list or by a web search. Albert is asked which one he means; none is put in its place | |

**Who may receive company text.** Every OpenRouter call sets the no-retention route. Its [rules](https://openrouter.ai/docs/guides/features/zdr) say: "Providers that do not retain your data are also unable to train on your data." Nace says in its API reference for these calls: "Nace keeps no request content". ScaleDown was named by Albert; SubQ may read real POP text since December 2 by his OK.

ScaleDown was retired from Oracle on December 1; testing it here is Albert's own order.

**What earlier tests of ScaleDown teach.** It found far fewer names and connections than the generative models (F1 0.644 against 0.748 on [names](evals/bakeoffs/company-map-2026-11/2026-11-03-stage-3-flat-extraction.md); about 60% of the known names in [messages](evals/bakeoffs/pm-intake-2026-11/2026-11-19-pm-intake-flat-extraction.md); F1 0.25 on [connections](evals/bakeoffs/2026-12-22-document-relations.md)). It was good at concrete things and weak at abstract ones. Short descriptions worked better than long ones. So the wording is chosen on the practice messages, a yes/no question first is one of the choices, and each model is judged on this job only.

**Sample.** 160 messages, drawn by chance with a posted seed, at most two with one subject: 136 from email conversations that name an item number, and 24 notes from ClickUp, where the buyer changes stand. Code first cuts quoted older mail and repeated lines, and ClickUp's own cards are left out. Only conversations collected since the private-talk cut was switched on (December 25) are used, so their private lines and passwords are already out. Items named in these messages are left out of the later draw of the 60. 40 messages are for practice, 120 are sealed.

**Marks.** Two AI sessions each marked the exact words for six kinds in all 160 messages, by reading, before any model had run and without seeing each other's marks: request, reason, wait, change, end, promised day. They agreed on 250 passages (F1 0.95 on the 120 sealed ones). A third decided the other 24. No candidate marks itself or another. A fingerprint of the marks is posted on #3109 before the first call with company text.

**The run.** Every model gets the same messages, the same six kinds and the same descriptions, in two wordings. For each model the wording, the cutoff (where it gives scores) and the use of the yes/no question are chosen on the 40 practice messages. Then everything is fixed and each model reads the 120 sealed messages twice.

**Counting, by code.** A passage is right when it shares at least half of its words with a marked passage of the same kind, counted on both together. A passage that does not stand word for word in the message is an unusable quote and counts as wrong. Reported for each model: right, wrong, missed, unusable quotes, passages given where nothing was marked, errors, time, and cost for 1,000 messages.

**Pass mark, fixed on December 31 before any run.** In both passes over the 120 sealed messages a model must reach all four:

1. at least **80%** of the passages it gives are right;
2. it finds at least **70%** of the marked passages;
3. for requests, waits and ends, each taken alone, the F1 score is at least **0.65**;
4. where a message holds nothing of a kind, it gives a passage in at most **5%** of the cases.

**Choice, fixed before any run.** A wrong passage counts twice as heavily as a missed one: points = right passages minus 2 × wrong ones, divided by the marked passages, averaged over the two passes. The passing model with the most points wins. If a cheaper passing model is within 0.03 points, the cheaper one wins. The practice choices use the same points. **If none passes, the test stops here and the numbers go to the coordinator.** The bake-off may cost at most $4, inside the $25.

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

**The 15 and 21 days.** The question does not say "sampling" or "3D". Before any question is asked, the trial must also list its five most important findings by itself. Code compares planned and real days for every step and kind of product, without being told which matters, and ranks them by days lost. The records do contain the pattern: where the plan gives the factory 15 days, 18 batches (24 items) took 24 days in the middle case, and 13 of the 18 ran over. Counted by item it is 22 days in the middle case. No record says "3D"; these are planters, watering cans, lap desks and similar.

*Trap:* Albert's example is written in POP's rule library, and Oracle reads that library. Repeating "15 and 21" from there scores **nothing**. Only figures calculated from the records count, with the number of batches.

**Three sets of answers:**

- **A. Oracle today**, through its normal way of answering, with everything it holds.
- **B. The trial**, from the records.
- **C. Control:** the same collected messages, dates and calculated days as B, but no records. This shows whether the records help, or only the smaller, cleaner pile and the calculations.

All three use the same model to write answers and the same check of each sentence.

**The answer key** is written first, from the original messages and system records, before anything is built, by an AI session that sees no version's records or answers. A second session checks it. Unclear points are removed before the run.

**Blind judging, by decision models** (Albert, December 30, 7:25 PM EST: "Judging blindly is exactly what decision model should be doing"). Code strips style marks, shuffles the answers and names them X, Y and Z.

| Judgment | Who makes it |
| --- | --- |
| Each expected point: right, missing or wrong | Two decision models, separately |
| Each sentence of an answer: supported, contradicted or not in the records | Code splits the sentences and compares days, dates and numbers with the system records. The two decision models judge the rest against the original messages and records: the passages cited plus the best matching ones of that piece. "Not in the records" is asked once more with a wider set of passages |
| "Not known" given or not | The two decision models |
| Scores and ranges | Code |

A sentence counts as a **wrong statement** when it is contradicted. "Not in the records" is reported separately. No part of the judging needs a writing model.

**The two judges: Drex Max v2.5 (Nace) and SubQ Snap 1.3 (SubQ).** Drex was the best decision model in both of our sentence tests: 102 of 122 and 90 of 118 hard cases right ([first](evals/bakeoffs/2026-12-30-decision-models-matching.md), [second](evals/bakeoffs/2026-12-30-answer-check-drex-savant.md)). Snap was right in 94 of 122, but accepts too easily (26 wrongly), so its cutoff must be set in practice. D1.3 Ultra scored the same as Snap, but does the sorting here. Gemini Decision 2 was the weakest at judging sentences (84). Neither judge does other work in this trial. Drex's supplier keeps text for 30 days; Albert accepted that for the sentence check (Q168), and private text is already removed.

**Proof before sealing.** An AI session that does not know the versions first marks by hand at least 200 expected points and 150 sentences. They come from the practice answers of B and C, 20 stored answers of today's Oracle from an earlier test, and at least 30 sentences made wrong on purpose. One half is used to set the cutoffs, the other half to test them. Each model must reach, on the second half:

- points: the same mark as by hand in at least **90%**, and at most 5% of the missing or wrong points marked right;
- sentences: at least **85%** of the contradicted ones found, and at most 5% of the supported ones called contradicted;
- no favorite: its agreement with the marks by hand differs by at most 5 points between versions.

If both pass, both judge. If one passes, it judges alone and 60 marks are read by hand instead of 20. **If neither passes, the test stops before the sealed pieces and this is reported. There is no silent return to a writing model.** Passing is not certain: on the hard cases above, both stayed below 90%.

**Afterwards.** Where the two disagree, a third AI session that does not know the version decides. An AI session also reads at least 20 marks by hand. The versions are revealed only after all marks are stored. If today's Oracle gives no answer because a search ran out of time, a known fault ([#1920](https://github.com/u2giants/theoracle/issues/1920)), the question is asked once more. If it fails again, it is left out of the comparison for all three versions and reported separately. Nobody at POP is asked for anything. Albert gets the 40 questions with the answers of A and B side by side, on a private page.

### Who does each step

The rule: a fixed choice goes to a decision model, anything countable to code, extraction to a model that marks exact words. A generative model is used only where free text must be written, plus the sentence check that all versions share.

| Step | Done by | Why |
| --- | --- | --- |
| Draw the pieces, join record numbers, collect candidates, drop repeated mail | Code | Exact matching and counting |
| Private? About the work? Which area? Belongs to this piece? Which label for leftover text? | Decision model, D1.3 Ultra | Fixed choices |
| Dates, stages, planned days, approval, item, licensor, customer, factory | Code, from DesignFlow, ClickUp and the order records | Already recorded |
| Who wrote it, to whom, when | Code, from the message header. Several receivers: D1.3 Ultra picks who was asked | Recorded, or a fixed choice |
| Side of a person outside POP | Code by address, then D1.3 Ultra | Fixed choice |
| Does this message hold a request, reason, wait, change, end or promised day? | Decision model, D1.3 Ultra | Yes or no |
| Mark the exact words of each | **The winner of section 2a** | Extraction: a generative model only if it wins there (Albert, December 31) |
| Turn "Friday" or "10/9" into a date | Code, from the date of the message | Countable |
| Kind of reason, if none is written | Decision model, D1.3 Ultra | Fixed choice |
| Check quotes, calculate days, rank overruns | Code | Exact comparison and sums |
| How it ended, right person asked | Decision model, D1.3 Ultra | Fixed choices |
| Which pieces a question is about | Code by item number, otherwise D1.3 Ultra | Exact match, then a fixed choice |
| Write the five findings and the answers | **Generative model, Claude Haiku 5.5** | Free text for people. Code picks and calculates the findings; the model only words them |
| Check each sentence before an answer goes out | **Generative model, Muse Ember 1.1, as in today's Oracle** | This is a fixed choice, but all versions must pass the same check as today's Oracle. Another check here would measure the check, not the idea |
| Judge the answers | Drex and Snap, with code | Fixed choices and counting |
| Write the answer key, mark by hand, settle disagreements | AI session | It sets the truth the models are measured against, so it cannot be one of them. Nothing it writes goes into a record |

Two places where a generative model still reads messages, so that nobody is surprised: today's Oracle (A) works as it does now, and in the control (C) the answering model gets the collected messages instead of records. Neither fills a record.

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

Prices per million units of text (tokens) on December 30: D1.3 Ultra $0.042; Claude Haiku 5.5 $0.10 in and $0.50 out; SubQ Snap 1.3 $0.02; Drex $0.06 (the listed price of version 2, taken for version 2.5).

| Work | Calculation, at its largest | Dollars |
| --- | --- | ---: |
| Extraction bake-off | Its own limit, section 2a. Most of it will not be needed | 4.00 |
| Sorting, D1.3 Ultra (decision model) | 60 pieces × 100 conversations × 4,000 tokens × 4 questions = 96 million | 4.03 |
| Yes/no before the extraction, D1.3 Ultra | 9,000 messages × 1,500 tokens | 0.57 |
| Extraction | 9,000 messages × 6 kinds × 20% with a yes × $0.00016, the dearest candidate in the first calls | 1.73 |
| Practice on the 12 pieces | 2 more rounds of both, 40% of the two lines above | 0.92 |
| Fixed choices in the records, D1.3 Ultra | 180 records × 20 choices × 4,000 | 0.60 |
| Answers of B and C, Claude Haiku 5.5 | 160 answers × (100,000 in + 10,000 out) = $2.40, plus $0.01 each for the sentence check | 4.00 |
| Practice answers of B and C | 24 answers × $0.025 | 0.60 |
| Answers of Oracle today | 80 answers, allowed $0.05 each | 4.00 |
| Judging points, Drex and Snap | 240 answers × 6 points × 3,000 | 0.35 |
| Judging sentences, Drex and Snap | 240 answers × 15 sentences × 4,000, plus 360 again × 20,000 | 1.73 |
| Proving the judges | 44 answers, two rounds | 0.76 |
| **Together** | | **23.29** |
| Reserve for failed calls and longer texts | about 7% | 1.71 |
| **Limit** | | **25.00** |

At most 9,000 messages are extracted, 150 for a piece on average. Records are made once; five pieces are run twice to check that the same text gives the same record. The run keeps its own count and stops before the call that would pass $25. A stop is reported, never topped up. The $0.05 for today's Oracle is an allowance: on December 30 all answer writing, including 40 test answers, cost $1.00. Not included: the AI chats that build the test, write the key and settle disagreements, which are not billed to Oracle.

The answering model and the sentence check are those Oracle uses now. The records are not made by the model that reads for Oracle today, so B against A compares the design together with the extraction model. B against C still shows what the records add.

**Release owner's view, December 30:** $25 fits beside the present limits if it is spread out. Conditions, all accepted:

- Everything except the 80 live questions runs on the separate tests-only key, at most $6 a day, after one made-up call for each model. A judge that key cannot reach is called at its own supplier and counted in the same $6 and $25. So neither the $30 a month for private-talk checks nor a daily stop of the live Oracle is touched.
- The 80 live questions run on Oracle's normal keys, at most 40 a day, one at a time, between 10 AM and 4 PM EST. Five go first to measure the real price. If 80 would cost more than $4, stop and report.
- All 80 come from one release. If a new release lands in between, that part starts again, within the same $25.
- No live question during a release or the hour after it, a report build, a search test or a paid batch. Ask the release owner on the day.
- The count checks the price **before** each call and includes failed and repeated calls.

**When and how long:** January 2, 2027 at the earliest, and only when the release owner writes "clear". The private-talk change goes first, because its money runs out about January 10. From "clear" the test takes about four to five days, because of the daily limits. The machine time is about five hours: roughly 100 minutes for 80 questions to the live Oracle, one after another, 90 minutes of extraction, an hour of sorting, and the judging.

## 7. The strongest argument against this, and the smallest useful test

**Against:** most of the value may come from dates that are already in DesignFlow. The 15 against 24 days was found for this plan with one small database query and no model. Late samples already gives a main cause for most late batches the same way. If so, Oracle needs a few good calculations per kind of work, not a new brain. Two more points weigh against the idea:

- Real work has no clean edges. One mail can cover forty items, and one sample can serve two customers. A wrong join gives a convincing story that is false, which is worse than a loose fact.
- We choose the kinds of work. What fits no kind is lost, just as things that were not names are lost today.

The test can show each of these: C and the pattern question for the first, point 5 for the second, the 50 leftover texts for the third.

**The simplest version that still proves something:** only the 24 samples, versions B and C, the questions about samples and the pattern question, two runs, judged the same way. No question to today's Oracle. It costs at most $8 and about two days. It would show whether records add anything to plain dates and messages, but not whether the result beats today's Oracle, which is what Albert was promised. **Recommended: the full test, run in this order.** Samples go first. If B does not cover at least 5 points more than C on the samples, the other kinds are not run. Only today's Oracle then answers the sample questions, so Albert still sees both sets, and the rest of the money stays unspent.

## 8. Steps after Albert's OK

| Step | Done when |
| --- | --- |
| 0. Extraction bake-off (section 2a) | A model passes; result on #3109 and in `evals/bakeoffs/`. If none passes: stop and report the numbers |
| 1. Write the draw rule, seed and lists on #3109, then draw | The seed is posted before the draw; pieces are kept privately |
| 2. Write and check the questions and the answer key | Stored and sealed before anything is built |
| 3. Build the collecting, sorting and record steps as a separate tool with its own local file | Tests pass for: quote not in source, wrong writer, one mail in two pieces, unknown field, money limit reached, version names hidden from the judges |
| 4. Practice on 12 pieces, prove the two judges, then seal instructions, cutoffs and code | Each judge's result against section 4 and the fingerprint are posted on #3109 |
| 5. Samples first, B and C, judged blind | Checked against the early stop in section 7 |
| 6. The other pieces, then today's Oracle, then judging | All marks stored before versions are revealed |
| 7. Report | Result on #3109, record in `evals/bakeoffs/`, private page for Albert, answer to section 5 |

**Safety:** the live database is only read, through the port meant for scripts (6543), one small indexed query at a time, with no full reading of the mention, relation or entity tables. Only sources an ordinary employee's answer may use are read: no closed, hidden or private ones. This is checked again just before text goes to a model. Names, messages, pieces, key and answers stay in Dropbox `ai/oracle-private`, and the archive of the finished test in `ai/bake-offs/theoracle`, never here. Undoing the test means deleting its private folder.
