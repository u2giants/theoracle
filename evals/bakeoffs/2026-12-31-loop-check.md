---
summary: "A model reads the sentences of a new step loop before it is stored: Muse Ember, which answers live, rejects every false loop of the unseen sample and keeps 15 of 18 real answers."
kind: decision
status: current
read-when: changing loop_check.md or how the contradictions scan stores a loop of steps
---

# Reading a loop of steps before it is stored (2026-12-31)

The scan stored a loop from the noted order of steps alone. Of the 11 loops it wrote on December 31, 10 were no
disagreement. Tracking: [#2857](https://github.com/u2giants/theoracle/issues/2857). The release owner asked for the test.

## Decision

**A new loop is read with `loop_check.md` on the seat that already judges statement pairs.** The seat names GPT-6
Luna, but Muse Ember 1.1 answers live (see Models), and it is as good on this task. A "no" is stored and not asked again. An unusable answer stores nothing.

## Sample and truth

- **21 live loops:** the 11 new ones of December 31 and 10 at random of the 130 closed that day.
- **7 made-up loops** (5 real, 2 false), because the 21 hold only two real ones, and both rest on the same two sentences.
- **14 more made-up loops** (6 real, 8 false), written before the first run on them, and the wording was not changed after it.
- Truth: the session that wrote the instruction. No other person or model judged.

## Models

- **GPT-6 Luna** (`openai/gpt-6-luna`), named by the seat: OpenRouter, temperature 0, 2,000 tokens at most. No host
  was chosen and the no-retention setting was missing, a mistake: the 21 live loops hold short work sentences. Since
  then every test sets both.
- **Muse Ember 1.1** (`meta/muse-ember-1.1`), which answers live: every recorded call of this seat from December 26 to 31
  was Ember. OpenRouter, host Azure only, no retention, temperature 0, low effort, 16,000 tokens at most. Live, Oracle
  calls it at Meta directly, with OpenRouter as second route.

## Result

| Wording | Model | Loops, 3 runs each | False loops rejected | Real loops kept |
|---|---|---|---|---|
| 1. Check each noted link | Luna | 28 | 63 of 63 | 7 of 21 |
| 2. Find one timeline that obeys every sentence | Luna | 28 | 63 of 63 | 11 of 21 |
| 3. As 2, and invent no second act or round (**chosen**) | Luna | 28 | 62 of 63, 1 empty answer | 21 of 21 |
| 3 | Ember | 28 | 61 of 63 | 21 of 21 |
| 3, on loops not used for the wording | Luna | 14 | 24 of 24 | 14 of 18 |
| **3, on loops not used for the wording** | **Ember** | 14 | **24 of 24** | **15 of 18** |

- The wording was written on the 28 with Luna, so only the 14 are a fair test. It was not changed for Ember.
- Ember loses one real loop in all three runs: it reads "shipment" as two shipments. It wrongly keeps one false loop in two of three runs.
- Cost: about 0.03 cents a loop with either model.

## The 241 open loops, read once by Ember

Nothing was stored. 13 "real", 228 "no"; 15 calls first failed at the host and were answered on a second try. 0.11 USD.

- All 13 "real" read by hand: 5 right (3 of them one disagreement), 5 wrong, 3 unclear (one pair of steps in one document).
- 18 of the 228 "no", drawn at random: all right.
- The usual mistake in a wrong "real": two acts under almost the same name, such as preparing and sending art files.

## Limits

- About half of the "real" answers on live loops are wrong, so a stored loop is a question to look at, not a finding.
- The real loops are nearly all made up; live ones are rare. A rejected loop is stored with its reason, so it can be read later.
- One live loop may be no disagreement at all: quality control may see a sample twice. The chosen wording keeps such a loop as a question.

Inputs: Albert's Dropbox, `ai/bake-offs/theoracle/2026-12-31-loop-check/`.
