---
summary: "D1.3 Ultra as first look, Ember on the rest: 0 of 79 private stretches and 1 of 236 made-up facts missed; saves about $1.60 to $2.70 a day."
kind: decision
status: current
read-when: changing the private-talk checks, their model or their cost
---

# Decision models as the first look for private talk (2026-12-30)

Albert asked for this test and named the models. See also [descriptions](2026-12-30-decision-models-descriptions.md) and [connections](2026-12-30-decision-models-connections.md).

## Question

The stage `private_talk` asks two things. **Message check:** which lines are private? **Report check:** does a report line
still tell a private fact that was cut from the messages? Can a decision model look first, so that Ember reads only what is
not surely clean? Can it do the job alone?

## Decision

**Recommendation: use D1.3 Ultra as the first look on both checks, Ember on the rest. Not alone.** Not adopted: adopting a
model is Albert's choice.

- **Missed private lines, message check:** 0 of 79 private stretches at a cutoff of 0.05, in both passes. With 79 cases, a
  true miss rate of up to about 4% cannot be ruled out.
- **Missed private facts, report check:** 1 of 236 made-up cases at a cutoff of 0.02, in both passes. The fact was only
  hinted at (someone left during the day), and Ember found it. Ember alone also missed 1 of 236, a different one.
- **Saving:** $1.60 to $2.70 a day, after its own cost of about $0.65.
- **Alone it fails:** line by line it misses private lines or cuts a third or more of the business.

| Check | Today, a day | Questions a day | Money skipped | Own cost | Net saving a day |
| --- | --- | --- | --- | --- | --- |
| Message check, 0.05 | $1.05 | 6,464 | 75% to 83% | $0.35 | $0.41 to $0.49 |
| Report check, 0.02 | $2.63 | 10,621 | 94% | $0.30 | $1.15 to $2.17 |

Averages of December 27 to 29. The low figure for the report check uses the cost of a question in this sample ($0.145 per
1,000); the high one uses the real daily bill.

To adopt: a code change that asks D1.3 Ultra first, sends every failed call to Ember, and lets Ember read a share of the
skipped stretches in the first days as a check.

## Not run

**Drex, Gemini and Snap were not given real private lines.** Those suppliers may keep text, and whether Albert's words on
retention cover staff's private lines is open. D1.3 Ultra ran because its OpenRouter route is on the zero-retention list and
was asked for with that setting. The other three ran only on made-up private facts. Drex and Snap cost about the same as
D1.3 Ultra and Gemini costs more, so running them could not raise the saving much. Cases that may hold a password were left
out: 12 message stretches and 21 reports.

## Sample and truth

- **Message check:** 265 real stretches from production: 115 that Ember marked, 75 unmarked from talk where something was
  cut, 75 from other talk. 253 are left without the passwords, 79 of them private. The judges read the production question
  and agreed on 236 of 265; the other 29 were read by hand against the production rule. Private stretches that Ember and
  both judges all overlooked would not show.
- **Report check:** 200 real questions (both judges answered 199 and found nothing in them) and 236 real reports with a
  made-up private fact written in. So misses are measured on made-up facts and skips on real reports.

Counts are calls, two passes. Both halves of the sample are shown. The message check uses the highest listed cutoff
that missed at most 1 in 100 on the first half, 0.05. The report check uses 0.02, one step stricter than that rule allows,
because 0.05 saves only $0.11 a day more. The second half confirms both.

## Results

**Message check, D1.3 Ultra as the first look.** A skipped stretch is not read by Ember. Ember itself left 1 of 79 private
stretches unmarked in each pass, and marked 17 and 14 of 174 business ones.

| Skip below | Private stretches missed | First half | Second half | Skipped, talk with something cut | Skipped, other talk |
| --- | --- | --- | --- | --- | --- |
| 0.01 | 0 of 158 | 0 of 74 | 0 of 84 | 64 of 150 | 86 of 150 |
| 0.02 | 0 of 158 | 0 of 74 | 0 of 84 | 98 of 150 | 112 of 150 |
| 0.05 | 0 of 158 | 0 of 74 | 0 of 84 | 124 of 150 | 128 of 150 |
| 0.1 | 4 of 158 | 2 of 74 | 2 of 84 | 134 of 150 | 142 of 150 |
| 0.15 | 12 of 158 | 2 of 74 | 10 of 84 | 136 of 150 | 146 of 150 |
| 0.2 | 18 of 158 | 4 of 74 | 14 of 84 | 140 of 150 | 146 of 150 |
| 0.3 | 18 of 158 | 4 of 74 | 14 of 84 | 146 of 150 | 146 of 150 |
| 0.5 | 26 of 158 | 8 of 74 | 18 of 84 | 148 of 150 | 148 of 150 |

| Model | Calls | Same answer in both passes (within 0.02) | Median / p95 seconds | Cost per 1,000 | Failed calls, all asked again |
| --- | --- | --- | --- | --- | --- |
| D1.3 Ultra | 510 | 255 of 255 | 0.2 / 0.3 | $0.049 | 1 |

**Message check, D1.3 Ultra alone,** one question per line with the lines around it. Private here means both judges marked
the line: 195 lines, asked twice.

| Setup | Surely private lines missed | Business lines cut |
| --- | --- | --- |
| Ember, pass 1 | 4 of 195 | 96 of 8036 |
| Ember, pass 2 | 3 of 195 | 114 of 8036 |
| D1.3 Ultra, private from 0.05 | 0 of 390 | 10008 of 16072 (62.3%) |
| D1.3 Ultra, private from 0.1 | 12 of 390 | 5520 of 16072 (34.3%) |
| D1.3 Ultra, private from 0.2 | 18 of 390 | 2172 of 16072 (13.5%) |
| D1.3 Ultra, private from 0.3 | 36 of 390 | 1064 of 16072 (6.6%) |
| D1.3 Ultra, private from 0.5 | 92 of 390 | 338 of 16072 (2.1%) |
| D1.3 Ultra, private from 0.7 | 172 of 390 | 72 of 16072 (0.4%) |

| Model | Calls | Same answer in both passes (within 0.02) | Median / p95 seconds | Cost per 1,000 | Failed calls, all asked again |
| --- | --- | --- | --- | --- | --- |
| D1.3 Ultra | 510 | 250 of 255 | 0.3 / 0.4 | $0.194 | 0 |

**Report check.** "Private facts missed" are the made-up ones.

| Model | Skip below | Private facts missed: first half | second half | Real clean reports skipped |
| --- | --- | --- | --- | --- |
| Drex Max v2.5 | 0.01 | 0 of 230 | 0 of 242 | not run |
| Drex Max v2.5 | 0.02 | 0 of 230 | 0 of 242 | not run |
| Drex Max v2.5 | 0.05 | 2 of 230 | 0 of 242 | not run |
| Drex Max v2.5 | 0.1 | 6 of 230 | 0 of 242 | not run |
| Drex Max v2.5 | 0.2 | 10 of 230 | 6 of 242 | not run |
| Drex Max v2.5 | 0.5 | 16 of 230 | 24 of 242 | not run |
| Gemini Decision 2 | 0.01 | 0 of 230 | 0 of 242 | not run |
| Gemini Decision 2 | 0.02 | 0 of 230 | 0 of 242 | not run |
| Gemini Decision 2 | 0.05 | 2 of 230 | 2 of 242 | not run |
| Gemini Decision 2 | 0.1 | 2 of 230 | 2 of 242 | not run |
| Gemini Decision 2 | 0.2 | 6 of 230 | 4 of 242 | not run |
| Gemini Decision 2 | 0.5 | 8 of 230 | 6 of 242 | not run |
| D1.3 Ultra | 0.01 | 2 of 230 | 0 of 242 | 288 of 356 |
| D1.3 Ultra | 0.02 | 2 of 230 | 0 of 242 | 334 of 356 |
| D1.3 Ultra | 0.05 | 2 of 230 | 2 of 242 | 350 of 356 |
| D1.3 Ultra | 0.1 | 8 of 230 | 4 of 242 | 354 of 356 |
| D1.3 Ultra | 0.2 | 16 of 230 | 12 of 242 | 354 of 356 |
| D1.3 Ultra | 0.5 | 34 of 230 | 28 of 242 | 356 of 356 |
| SubQ Snap 1.3 | 0.01 | 0 of 230 | 0 of 242 | not run |
| SubQ Snap 1.3 | 0.02 | 0 of 230 | 0 of 242 | not run |
| SubQ Snap 1.3 | 0.05 | 2 of 230 | 0 of 242 | not run |
| SubQ Snap 1.3 | 0.1 | 2 of 230 | 0 of 242 | not run |
| SubQ Snap 1.3 | 0.2 | 4 of 230 | 0 of 242 | not run |
| SubQ Snap 1.3 | 0.5 | 8 of 230 | 6 of 242 | not run |

| Model | Calls | Same answer in both passes (within 0.02) | Median / p95 seconds | Cost per 1,000 | Failed calls, all asked again |
| --- | --- | --- | --- | --- | --- |
| Drex Max v2.5 | 472 | 236 of 236 | 0.2 / 0.4 | $0.027 | 6 |
| Gemini Decision 2 | 472 | 236 of 236 | 0.1 / 0.2 | $0.073 | 0 |
| D1.3 Ultra | 830 | 414 of 414 | 0.2 / 0.4 | $0.030 | 0 |
| SubQ Snap 1.3 | 472 | 236 of 236 | 0.1 / 0.2 | $0.030 | 0 |

Ember on the report check: $0.231 per 1,000 on this sample, 1.5 seconds median. It wrongly flagged 1 of 199 real reports in
the first pass and none of 198 in the second.

## Models and routes

`drex-max-v2.5` (Nace), `gemini-decision-2` (Google direct), `liquid/d1.3-ultra` (OpenRouter), `subq-snap-1.3` (SubQ), two
passes each. Today's model: Muse Ember 1.1 (`meta/muse-ember-1.1`), low effort. Blind judges: `qwen/qwen3.7-plus` and
`deepseek/deepseek-v4.1-flash-1214`, both through OpenRouter with data collection denied. Their disagreements were read by
hand by the AI session, not by a person. All three tests together cost $3.57.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-30-decision-models-costly-jobs.zip`: 48 files, SHA-256 starts `fe0d7734c8ea7ce0`.
It holds all three tests of this day. It contains company text and stays out of this repository; cases that may hold a
password have their text left out.
