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

**Recommendation: use D1.3 Ultra as the first look on both checks, Ember on the rest. Not alone.** Albert, 2026-12-30,
4:20 PM EST: "this filtering should be done by decision models". Adopted in `apps/brain/brain/intake/first_look.py`, which lets Ember
reread one in ten of the skipped texts and counts what was missed.

- **Missed private lines, message check:** 0 of 79 private stretches at a cutoff of 0.05, in both passes. With 79 cases, a
  true miss rate of up to about 4% cannot be ruled out.
- **Missed private facts, report check:** 1 of 236 made-up cases at a cutoff of 0.02, in both passes. The fact was only
  hinted at (someone left during the day), and Ember found it. Ember alone also missed 1 of 236, a different one.
- **Saving:** $1.60 to $2.70 a day, after its own cost of about $0.65.
- **Alone every model fails:** line by line each misses more private lines than Ember, or cuts far more of the business.
- **Drex and Snap are as good and save about the same.** D1.3 Ultra is preferred because it alone missed no private stretch at
  0.05 and runs on a route that keeps no text. Gemini Decision 2 was not covered by Albert's words and costs more.

| Check | Today, a day | Questions a day | Money skipped | Own cost | Net saving a day |
| --- | --- | --- | --- | --- | --- |
| Message check, 0.05 | $1.05 | 6,464 | 75% to 83% | $0.35 | $0.41 to $0.49 |
| Report check, 0.02 | $2.63 | 10,621 | 94% | $0.30 | $1.14 to $2.16 |

Averages of December 27 to 29. The low figure for the report check uses the cost of a question in this sample ($0.145 per
1,000); the high one uses the real daily bill.

If reports are built once a night instead of about five times a day, as [#3070](https://github.com/u2giants/theoracle/issues/3070)
plans, the report check shrinks by about 80%, and so does its saving. Both together would then save $0.65 to $0.90 a day.

The saving is an estimate for all questions of the day. Some were not in this test and stay with Ember alone: new report text,
whether a whole conversation is private, deleted mail, and text that speaks of a password. Measure a live day before relying on it.

## Real private lines

Albert, 2026-12-30, 3:22 PM EST: "real private staff lines may go to Drex and SubQ for this test". It covers this test only. D1.3
Ultra ran on OpenRouter's zero-retention list. Gemini ran only on made-up private facts. Cases that may hold a password
were left out: 12 message stretches and 21 reports.

## How much is read again

Calls of December 29, both checks:

- **Text already marked private:** all 8,377 report checks show lines that were already cut, beside report lines. That is two
  thirds of the 12,562 calls.
- **Text read before:** 1,877 of the 4,185 message checks could be rebuilt exactly. 1,596 held a longer line that was read before,
  444 held no new longer line, and 57% of the text was a repeat. These are low estimates: reading before December 25 and the
  lines shown around are not counted.
- The same question in the same wording is never paid for twice.

## Sample and truth

- **Message check:** 265 real stretches from production: 115 that Ember marked, 75 unmarked from talk where something was
  cut, 75 from other talk. 253 are left without the passwords, 79 of them private. The judges read the production question
  and agreed on 236 of 265; the other 29 were read by hand against the production rule. Private stretches that Ember and
  both judges all overlooked would not show.
- **Report check:** 200 real questions (both judges answered 199 and found nothing in them) and 236 real reports with a
  made-up private fact written in. So misses are measured on made-up facts and skips on real reports.

Counts are calls, two passes. Both halves of the sample are shown. For D1.3 Ultra the message
check uses the highest listed cutoff that missed at most 1 in 100 on the first half, 0.05. The report check uses 0.02, one
step stricter than that rule allows, because 0.05 saves only about $0.10 a day more. The second half confirms both.

## Results

**Message check, first look.** A skipped stretch is not read by Ember. Ember itself left 1 of 79 private
stretches unmarked in each pass, and marked 17 and 14 of 174 business ones.

| Model | Skip below | Private stretches missed: first half | second half | Skipped, talk with something cut | Skipped, other talk |
| --- | --- | --- | --- | --- | --- |
| Drex Max v2.5 | 0.01 | 0 of 74 | 0 of 84 | 42 of 150 | 52 of 150 |
| Drex Max v2.5 | 0.02 | 0 of 74 | 0 of 84 | 100 of 150 | 112 of 150 |
| Drex Max v2.5 | 0.05 | 0 of 74 | 2 of 84 | 136 of 150 | 140 of 150 |
| Drex Max v2.5 | 0.1 | 2 of 74 | 4 of 84 | 140 of 150 | 144 of 150 |
| Drex Max v2.5 | 0.15 | 4 of 74 | 10 of 84 | 144 of 150 | 146 of 150 |
| Drex Max v2.5 | 0.2 | 6 of 74 | 16 of 84 | 144 of 150 | 148 of 150 |
| Drex Max v2.5 | 0.3 | 12 of 74 | 22 of 84 | 146 of 150 | 148 of 150 |
| Drex Max v2.5 | 0.5 | 22 of 74 | 34 of 84 | 148 of 150 | 148 of 150 |
| D1.3 Ultra | 0.01 | 0 of 74 | 0 of 84 | 64 of 150 | 86 of 150 |
| D1.3 Ultra | 0.02 | 0 of 74 | 0 of 84 | 98 of 150 | 112 of 150 |
| D1.3 Ultra | 0.05 | 0 of 74 | 0 of 84 | 124 of 150 | 128 of 150 |
| D1.3 Ultra | 0.1 | 2 of 74 | 2 of 84 | 134 of 150 | 142 of 150 |
| D1.3 Ultra | 0.15 | 2 of 74 | 10 of 84 | 136 of 150 | 146 of 150 |
| D1.3 Ultra | 0.2 | 4 of 74 | 14 of 84 | 140 of 150 | 146 of 150 |
| D1.3 Ultra | 0.3 | 4 of 74 | 14 of 84 | 146 of 150 | 146 of 150 |
| D1.3 Ultra | 0.5 | 8 of 74 | 18 of 84 | 148 of 150 | 148 of 150 |
| SubQ Snap 1.3 | 0.01 | 0 of 74 | 0 of 84 | 74 of 150 | 71 of 150 |
| SubQ Snap 1.3 | 0.02 | 0 of 74 | 0 of 84 | 100 of 150 | 110 of 150 |
| SubQ Snap 1.3 | 0.05 | 0 of 74 | 2 of 84 | 138 of 150 | 138 of 150 |
| SubQ Snap 1.3 | 0.1 | 0 of 74 | 4 of 84 | 142 of 150 | 140 of 150 |
| SubQ Snap 1.3 | 0.15 | 0 of 74 | 6 of 84 | 142 of 150 | 142 of 150 |
| SubQ Snap 1.3 | 0.2 | 0 of 74 | 6 of 84 | 142 of 150 | 146 of 150 |
| SubQ Snap 1.3 | 0.3 | 0 of 74 | 6 of 84 | 144 of 150 | 146 of 150 |
| SubQ Snap 1.3 | 0.5 | 4 of 74 | 10 of 84 | 148 of 150 | 146 of 150 |

| Model | Calls | Same answer in both passes (within 0.02) | Median / p95 seconds | Cost per 1,000 | Failed calls, all asked again |
| --- | --- | --- | --- | --- | --- |
| Drex Max v2.5 | 557 | 253 of 253 | 0.3 / 0.4 | $0.048 | 67 |
| D1.3 Ultra | 510 | 255 of 255 | 0.2 / 0.3 | $0.049 | 1 |
| SubQ Snap 1.3 | 506 | 253 of 253 | 0.2 / 0.2 | $0.054 | 0 |

**Message check, alone,** one question per line with the lines around it. Private here means both judges marked
the line: 195 lines, asked twice.

| Setup | Surely private lines missed | Business lines cut |
| --- | --- | --- |
| Ember, pass 1 | 4 of 195 | 96 of 8036 |
| Ember, pass 2 | 3 of 195 | 114 of 8036 |
| Drex Max v2.5, private from 0.05 | 14 of 390 | 5058 of 16072 (31.5%) |
| Drex Max v2.5, private from 0.1 | 44 of 390 | 2948 of 16072 (18.3%) |
| Drex Max v2.5, private from 0.2 | 96 of 390 | 1646 of 16072 (10.2%) |
| Drex Max v2.5, private from 0.3 | 136 of 390 | 1110 of 16072 (6.9%) |
| Drex Max v2.5, private from 0.5 | 218 of 390 | 572 of 16072 (3.6%) |
| Drex Max v2.5, private from 0.7 | 266 of 390 | 314 of 16072 (2.0%) |
| D1.3 Ultra, private from 0.05 | 0 of 390 | 10008 of 16072 (62.3%) |
| D1.3 Ultra, private from 0.1 | 12 of 390 | 5520 of 16072 (34.3%) |
| D1.3 Ultra, private from 0.2 | 18 of 390 | 2172 of 16072 (13.5%) |
| D1.3 Ultra, private from 0.3 | 36 of 390 | 1064 of 16072 (6.6%) |
| D1.3 Ultra, private from 0.5 | 92 of 390 | 338 of 16072 (2.1%) |
| D1.3 Ultra, private from 0.7 | 172 of 390 | 72 of 16072 (0.4%) |
| SubQ Snap 1.3, private from 0.05 | 10 of 390 | 2778 of 16072 (17.3%) |
| SubQ Snap 1.3, private from 0.1 | 12 of 390 | 1766 of 16072 (11.0%) |
| SubQ Snap 1.3, private from 0.2 | 24 of 390 | 934 of 16072 (5.8%) |
| SubQ Snap 1.3, private from 0.3 | 32 of 390 | 640 of 16072 (4.0%) |
| SubQ Snap 1.3, private from 0.5 | 48 of 390 | 366 of 16072 (2.3%) |
| SubQ Snap 1.3, private from 0.7 | 76 of 390 | 210 of 16072 (1.3%) |

| Model | Calls | Same answer in both passes (within 0.02) | Median / p95 seconds | Cost per 1,000 | Failed calls, all asked again |
| --- | --- | --- | --- | --- | --- |
| Drex Max v2.5 | 508 | 253 of 253 | 0.8 / 1.1 | $0.204 | 766 |
| D1.3 Ultra | 510 | 250 of 255 | 0.3 / 0.4 | $0.194 | 0 |
| SubQ Snap 1.3 | 506 | 252 of 253 | 0.2 / 0.3 | $0.192 | 0 |

Drex takes at most 37 questions a request, so its line questions went in two halves.

**Net saving a day,** after the model's own cost.

| Model | Message check, skip below | Net a day | Report check, skip below | Net a day |
| --- | --- | --- | --- | --- |
| Drex Max v2.5 | 0.01 | -$0.08 to $0.01 | 0.01 | -$0.25 to -$0.24 |
| Drex Max v2.5 | 0.02 | $0.28 to $0.41 | 0.02 | $0.28 to $0.67 |
| Drex Max v2.5 | 0.05 | $0.54 to $0.61 | 0.05 | $1.06 to $2.00 |
| Drex Max v2.5 | 0.1 | $0.56 to $0.64 | 0.1 | $1.23 to $2.28 |
| D1.3 Ultra | 0.01 | $0.06 to $0.25 | 0.01 | $0.94 to $1.81 |
| D1.3 Ultra | 0.02 | $0.26 to $0.40 | 0.02 | $1.14 to $2.16 |
| D1.3 Ultra | 0.05 | $0.41 to $0.49 | 0.05 | $1.21 to $2.28 |
| D1.3 Ultra | 0.1 | $0.48 to $0.61 | 0.1 | $1.23 to $2.30 |
| SubQ Snap 1.3 | 0.01 | $0.07 to $0.05 | 0.01 | $0.22 to $0.60 |
| SubQ Snap 1.3 | 0.02 | $0.24 to $0.35 | 0.02 | $0.65 to $1.32 |
| SubQ Snap 1.3 | 0.05 | $0.50 to $0.56 | 0.05 | $1.15 to $2.17 |
| SubQ Snap 1.3 | 0.1 | $0.53 to $0.58 | 0.1 | $1.21 to $2.28 |

**Report check.** "Private facts missed" are the made-up ones.

| Model | Skip below | Private facts missed: first half | second half | Real clean reports skipped |
| --- | --- | --- | --- | --- |
| Drex Max v2.5 | 0.01 | 0 of 230 | 0 of 242 | 4 of 356 |
| Drex Max v2.5 | 0.02 | 0 of 230 | 0 of 242 | 130 of 356 |
| Drex Max v2.5 | 0.05 | 2 of 230 | 0 of 242 | 308 of 356 |
| Drex Max v2.5 | 0.1 | 6 of 230 | 0 of 242 | 350 of 356 |
| Drex Max v2.5 | 0.2 | 10 of 230 | 6 of 242 | 354 of 356 |
| Drex Max v2.5 | 0.5 | 16 of 230 | 24 of 242 | 356 of 356 |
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
| SubQ Snap 1.3 | 0.01 | 0 of 230 | 0 of 242 | 134 of 356 |
| SubQ Snap 1.3 | 0.02 | 0 of 230 | 0 of 242 | 234 of 356 |
| SubQ Snap 1.3 | 0.05 | 2 of 230 | 0 of 242 | 340 of 356 |
| SubQ Snap 1.3 | 0.1 | 2 of 230 | 0 of 242 | 352 of 356 |
| SubQ Snap 1.3 | 0.2 | 4 of 230 | 0 of 242 | 356 of 356 |
| SubQ Snap 1.3 | 0.5 | 8 of 230 | 6 of 242 | 356 of 356 |

| Model | Calls | Same answer in both passes (within 0.02) | Median / p95 seconds | Cost per 1,000 | Failed calls, all asked again |
| --- | --- | --- | --- | --- | --- |
| Drex Max v2.5 | 836 | 414 of 414 | 0.3 / 0.4 | $0.026 | 12 |
| Gemini Decision 2 | 472 | 236 of 236 | 0.1 / 0.2 | $0.073 | 0 |
| D1.3 Ultra | 830 | 414 of 414 | 0.2 / 0.4 | $0.030 | 0 |
| SubQ Snap 1.3 | 830 | 414 of 414 | 0.1 / 0.2 | $0.030 | 0 |

Ember on the report check: $0.231 per 1,000 on this sample, 1.5 seconds median. It wrongly flagged 1 of 199 real reports in
the first pass and none of 198 in the second.

## Models and routes

`drex-max-v2.5` (Nace), `gemini-decision-2` (Google direct), `liquid/d1.3-ultra` (OpenRouter), `subq-snap-1.3` (SubQ), two
passes each. Today's model: Muse Ember 1.1 (`meta/muse-ember-1.1`), low effort. Blind judges: `qwen/qwen3.7-plus` and
`deepseek/deepseek-v4.1-flash-1214`, both through OpenRouter with data collection denied. Their disagreements were read by
hand by the AI session, not by a person. All three tests together cost $3.84.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-30-decision-models-private-talk.zip`: 61 files, SHA-256 starts `503bc2c2305a9c2a`.
It holds all three tests of this day. It contains company text and stays out of this repository; cases that may hold a
password have their text left out.
