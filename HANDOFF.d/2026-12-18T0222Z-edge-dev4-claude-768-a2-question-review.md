---
issue: 768
status: BLOCKED
owner: claude/a2-wrap-768 (independent auditor for A2; the next auditor session takes it over)
---
# Handoff: independent auditor, A2 question review and pilot grading (#768)

**Stop if you build, tune or coordinate Oracle.** R1's builder, anyone who built or tuned B4 or C1, and every coordinator may read this file but must not open the private folder, the review page, the questions, the answers or the seed. Only a fresh independent auditor session may. This public file holds no question, answer or person's name.

## 0. Business decisions only the owner can make

1. Mark each of the 40 trial questions Correct or Incorrect on the private review page, with a reason when Incorrect. Nobody can do this for the owner. 39 remain.

Nothing else. Do not ask the owner to sort, edit or approve anything technical.

## 1. What this application is

Oracle is the private company brain of POP Creations, a licensed home-decor company. It reads company mail, Teams chats, ClickUp and order systems and answers staff questions. Code: [u2giants/theoracle](https://github.com/u2giants/theoracle). The web app runs on Vercel, the "Brain" service on Coolify, the data in Supabase. Its purpose is in [AGENTS.md section 0](https://github.com/u2giants/theoracle/blob/main/AGENTS.md): understand who asks whom and why, fix causes, leave people little work.

Step A2 of [the evidence plan](https://github.com/u2giants/theoracle/blob/main/plan_oracle_evidence_refactor.md) builds an independent exam: 40 real past questions (the "pilot") with answers proven from original records. Passing needs at least 34 of 40, plus the other pilot criteria in section 10 of the plan. Step D1 (filtering and extraction trials) cannot start before the pilot passes.

## 2. What we set out to do

Build and seal the 40. The owner rejected an earlier 306-question draft because it sorted questions by the asker's department without understanding them. He asked for questions grouped by department, a correct/incorrect choice, a reason box, and that each reason be learned from generally: "don't just apply it narrowly. re-look at your assumptions".

## 3. Current state (2026-12-17, 9:20 PM EST)

- Done: 434 conversation families read for understanding, 247 eligible, inventory sealed, seed made once, 40 drawn (8 per category, 20 exception-heavy), answer key sealed with every quoted passage checked word for word. Merged in [#1841](https://github.com/u2giants/theoracle/pull/1841). Digests are in [the registration](https://github.com/u2giants/theoracle/blob/main/evals/oracle-acceptance/README.md).
- Re-verified tonight: the draw replays identically and the digests match.
- **Review page: 1 of 40 marked (correct), 0 rejected, no reasons entered.** The owner has not finished.
- Pilot order histories: 8 delivered, 1 partial. Short: a missing-receipt control and one proven complete journey.
- Question types short by one each: missed inspection, split order.
- Not started: pilot run and grading; 160 unseen questions; 40 unseen histories; live draw (L1); E1 custody duties.
- R1 is finished and live. The independent check of it is concluded; nothing is owed to it.
- This work has no deployment and no database change.

## 4. What did not work

- Labelling a question with the asker's recorded department: wrong owner, and the owner called it treating the symptom. Department now means the function that owns the answer.
- Drawing before checking that the conversation held a real answer: 5 drawn items had none and were replaced, before any Oracle answer was seen, by the next same-category reserve.
- Looking conversations up by family digest: no matches. Message digests work.
- Taking the asker from quoted mail text: wrong person. Use the sender field.
- Proof-of-delivery fields do not exist in the ERP copy. Use ColdLion invoice quantity net of reversals, which the owner says is issued only after delivery proof.
- Lowering a floor or translating questions to fill thin language groups is not allowed. Mandarin Sourcing had 9 families against a floor of 10.

## 5. Findings the next auditor needs

- 11 of the 40 answer references are below 0.6 confidence; each lists its gaps. Check these first if a mark disagrees.
- The published draw digest is the SHA-256 of canonical JSON (sorted keys, no spaces), not of the file bytes.
- Four unproven assumptions, to re-examine with every rejection: department means the function that owns the answer; about 10 messages around a question are enough context (a known weakness: later replies or reversals can be missed); the role descriptions are the auditor's notes, not the owner's; one reply counts as the answer.

### Where the private material is

- In the owner's Dropbox, Oracle private area, evidence-refactor, folder named "auditor-sealed". It syncs to the owner's PCs. Start with `AUDITOR_RECORD.md` there: it lists the digests, the review page address and the tools.
- Inventory: `question_inventory_sealed.jsonl`. Seed: `seed_questions.txt` (never print, never reroll). Draw: `pilot_question_spec.json` and `pilot_question_draw.json`. Final 40 and replacements: `pilot_question_final.json`. Answers: `pilot_answer_key.jsonl`. Histories: `pilot_histories.json`. Source conversations: `candidate_threads.json` and `candidate_threads_rerun.json`. The `tools` subfolder has the replay script, thread reader and page source.
- A new auditor first adds a dated identity and independence line to `AUDITOR_RECORD.md`, then runs `tools/replay.py` with two arguments: the private folder and the repository's `evals/oracle-acceptance` folder. Every "replay equal" value must be True.

### How to read the marks

- The page is the owner's private Claude artifact "Oracle trial: 40 questions". Its address and id are in `AUDITOR_RECORD.md`.
- Call the claude-artifacts tool `db_list` with that id and collection `reviews`. There is one entry per marked question: `question_id`, `dept`, `verdict` (`correct` or `incorrect`), `reason`, `at` (UTC). A missing entry means not reviewed, never approved. An incorrect entry with an empty reason is still a rejection: look for the likely cause in the source first.
- Do not republish the page in a way that changes question ids or clears the entries.

### How a rejection becomes a general rule

1. Re-read the whole source conversation, including later messages, beside the owner's reason.
2. Write the general mistake, not the single correction: what was misunderstood about who asks whom, why, who owns the answer, or what counts as an answer. State which assumption above it breaks.
3. Record it as a rule in `AUDITOR_RECORD.md` with the reason, one example it catches and one it must not catch.
4. Test that rule on all 40, then all 247 eligible families, not only the rejected one. Fix every case it hits.
5. If an item becomes ineligible, take the next same-category reserve from the sealed draw and log why. Never reroll the seed or hand-pick. If only the wording, department or answer was wrong, correct it and keep the item.
6. Reseal the key with a new digest and keep the old version. Publish only counts, digests and the rule in general words in the registration.
7. If the rule also exposes a fault in Oracle itself, give the builder the rule in general words only, never the question or answer.
8. Show the owner only changed or replacement items, never all 40 again. Changes are allowed only until Oracle's first answer to the pilot is seen; after that a changed label voids the run.

## 6. Next steps, in order

1. Start a fresh independent auditor session, not a coordinator and not a builder. Worked when: its identity line is recorded and the replay is all True.
2. Read the marks. Process those present and leave the rest with the owner. Worked when: the count of entries is stated and each rejection went through the eight steps above.
3. When all 40 are marked and changes are accepted, reseal. Worked when: the registration shows the final digest and 40 questions, 8 per category, at least 16 exception-heavy.
4. Settle the shortfalls (missing-receipt control, complete journey, missed inspection, split order): search further reserves and original records, or record limited coverage. Never award a pass for a gap. Worked when: each has a case or a written gap.
5. Build the private run manifest described under "Draw" in [the registration](https://github.com/u2giants/theoracle/blob/main/evals/oracle-acceptance/README.md), then run the pilot through [the evaluator](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/eval/run.py) and [the gate](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/eval/gate.py). The auditor grades; builders get scores and general error types only. Any Brain release goes through the coordinator. Worked when: the gate accepts the manifest and returns a recorded pass or fail against section 10 of the plan.
6. Update rows A2 and D1 in [the plan](https://github.com/u2giants/theoracle/blob/main/plan_oracle_evidence_refactor.md) and tell the coordinator the counts and outcome. Worked when: D1 is released or the failures are listed.
7. For the full assessment: adjudicate 40 unseen histories (at least 32 delivered, in the fixed ranked order), draw 160 unseen questions (32 per category, floors in the registration), keep them sealed until E1, then make the separate live draw. Worked when: every row of the registration's last table is closed.
8. At the end of each step, re-read the later plan steps and report anything that changed for them.

## 7. Constraints

- The auditor never designs, builds or tunes R1, B4, C1 or anything graded, and never uses Oracle's answers or derived tables as the key.
- No approver or employee is contacted about questions before the owner's review is done. Staff never see mailboxes or individual emails.
- Production is read-only. Use the transaction pooler on port 6543, never the session pooler.
- This repository is public: no names, questions, answers or seed. Never merge with a failing check.

## 8. Access

- GitHub login `u2giants`. Supabase, 1Password and claude-artifacts tools were connected on edge-dev4. The database login is in 1Password vault `vibe_coding`; the tools take it by reference from the environment.
- The key that decrypts a new candidate collection exists only on edge-dev4, in the auditor's local folder. The remaining pilot work does not need it; a new collection can use a new key pair.

## 9. Risks

- The owner's reasons may overturn an assumption and change many items. That is expected, not a failure.
- Separation between auditor and builders is by instruction only. All sessions share the owner's PCs.
- This file replaces the 2026-12-14 source-auditor handoff ([#1719](https://github.com/u2giants/theoracle/pull/1719), merged). Its open work is in steps 4, 5 and 7, its dead ends in section 4.

Retire this file when A2 is closed and step 7 is finished or carried into a newer handoff.
