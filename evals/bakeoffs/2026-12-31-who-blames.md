---
summary: "Which decision model tells whether a person blames somebody, and the answer writer with the new line on names."
kind: decision
status: current
read-when: changing the blame check, its question, cutoffs or models (names.py), or the answer prompts' line on names
---

# Who blames somebody in an answer (2026-12-31)

An answer may name who said something, except when the words blame somebody (Albert, December 31, 2026,
[the rule](../../docs/answer-names.md)). Tracking: [#3259](https://github.com/u2giants/theoracle/issues/3259).
The coordinator asked for a decision model instead of a writing model; the session chose the two candidates.

## Decision

- **Gemini Decision 2 first, name hidden from 0.15.** No blaming name shown in 226 calls, 4 of 220 other names hidden needlessly.
- **D1.3 Ultra when Gemini gives no answer, hidden from 0.2.** Also none shown, but 28 of 220 hidden needlessly.
- No answer from either, or another model in the seat: the name goes.
- **The new prompt line ships.** Real answers name people more often, and the check removes the names it should.

## a) The yes/no question

**Sample:** 227 made-up sentences with a source line, no real person or message. 80 written by the session; 121 fresh
ones by Claude Haiku 5.5, labelled blind by DeepSeek 1214 and then read by the session; 26 more by the session after b), for sentences that
need the one before them and for corrections to samples. Four of the 121 are borderline and not counted. No human labelled.
The last 26 were written after faults seen in b), so they are no blind proof.

Both models on OpenRouter's decisions endpoint, no data kept, no other host allowed; Gemini on google-vertex. Two passes, no errors.

| | Gemini Decision 2, from 0.15 | D1.3 Ultra, from 0.2 |
| --- | --- | --- |
| Blaming name shown, of 226 | 0 | 0 |
| Other name hidden needlessly, of 220 | 4 | 28 |
| Blaming name shown at 0.5 | 4 | 2 |
| Time, middle / slowest twentieth | 0.6 s / 0.7 s | 0.5 s / 0.6 s |
| Cost of 1,000 questions | $0.025 | $0.009 |

The first wording counted plain corrections to a sample ("the hat is too large") as blame. One more half sentence in the
"no blame" description ended that for most; the numbers above are for the final wording.

## b) The writer, old line against new

20 real questions, each with the passages around one real passage plus those of another question, several with a complaint in
them. Claude Haiku 5.5, the live answer model, on amazon-bedrock, no data kept, temperature 0. No search, decisions or
sentence check in this test: only the local prompt, the writer and the blame check. The session read all answers.

| Of 20 answers | Old line | New line | New line, after the check |
| --- | --- | --- | --- |
| Name somebody | 13 | 18 | 16 |
| Changed by the check | | | 4 |

- The writer does not keep the rule alone: in 3 runs of the new line it named somebody who complained each time. The check took those names out.
- One case is open to argument: a colleague who says a customer's arrangement "can't continue" kept the name in the last run and lost it in the one before.
- Runs 1 and 2 showed four faults, now fixed: whole lines were judged at once, a firm with a person's name came out garbled, the note about a
  left-out detail said that it was blame, and a question about a person lost the name everywhere.
- The global prompt got the same line and was not tested.

## Cost and evidence

About $0.25 in all, on the tests-only OpenRouter key. Harness, cases, raw replies and the private answers:
`Dropbox/ai/bake-offs/theoracle/2026-12-31-who-blames.zip`, 22 files, SHA-256 starts `bc2ea36822e5327f`.
