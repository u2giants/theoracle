---
summary: "A model reads the sentences of a new step loop before it is stored: it rejects every false loop of the sample and keeps most real ones."
kind: decision
status: current
read-when: changing loop_check.md or how the contradictions scan stores a loop of steps
---

# Reading a loop of steps before it is stored (2026-12-31)

The scan stored a loop from the noted order of steps alone. Of the 11 loops it wrote on December 31, 10 were no
disagreement. Tracking: [#2857](https://github.com/u2giants/theoracle/issues/2857). The release owner asked for the test.

## Decision

**A new loop is read with `loop_check.md` on the seat that already judges statement pairs.** A "no" is stored and
not asked again. An unusable answer stores nothing.

## Sample and truth

- **21 live loops:** the 11 new ones of December 31 and 10 at random of the 130 closed that day.
- **7 made-up loops** (5 real, 2 false), because the 21 hold only two real ones, and both rest on the same two sentences.
- **14 more made-up loops** (6 real, 8 false), written before the first run on them, and the wording was not changed after it.
- Truth: the session that wrote the instruction. No other person or model judged.

Model: GPT-6 Luna (`openai/gpt-6-luna`), the model of that seat, on OpenRouter with the tests-only key, temperature 0, 2,000 tokens at most. The live scan may use another route.

## Result

| Wording | Sample, 3 runs each | False loops rejected | Real loops kept |
|---|---|---|---|
| 1. Check each noted link | 28 | 63 of 63 | 7 of 21 |
| 2. Find one timeline that obeys every sentence | 28 | 63 of 63 | 11 of 21 |
| 3. As 2, and invent no second act or round (**chosen**) | 28 | 62 of 63, 1 empty answer | 21 of 21 |
| 3, on loops not used for the wording | 14 | 24 of 24 | 14 of 18 |

- The four lost real loops are one loop in all three runs ("open the style guide" against "look at the style guide") and one in a single run.
- Wordings 1 and 2 were changed after reading the errors on the 28, so only the last line is a fair test.
- Cost: about 0.03 cents a loop; all 294 calls 0.08 USD.

## Limits

- The real loops are nearly all made up; live ones are rare. A rejected loop is stored with its reason, so it can be read later.
- One live loop may be no disagreement at all: quality control may see a sample twice. The chosen wording keeps such a loop as a question.

Inputs: Albert's Dropbox, `ai/bake-offs/theoracle/2026-12-31-loop-check/`.
