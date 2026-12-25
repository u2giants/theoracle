---
summary: "Five cheap models compared on finding private talk in Teams call transcripts: Muse Ember 1.1 ships; a call with 11% or more private words is left out whole."
kind: decision
status: current
read-when: changing the meeting private-talk filter, its model, its rule or its limit
---

# Finding private talk in meeting transcripts (2026-12-24)

Albert, 2026-12-24 (Q115): Oracle may read Teams calls, "but only after a private-talk filter is built and tested".
Tracking issue: [#520](https://github.com/u2giants/theoracle/issues/520). The session chose the candidates.

## Decision

**Use Muse Ember 1.1, the model that already holds the `flat` seat, and leave out a whole call when 11% or more of its words are private.**
Code: `apps/brain/brain/meetings/private.py`, rule in `apps/brain/brain/prompts/meeting_private.md`.

The filter has no backup model: GLM-5.3 Flash, the seat's backup, left more private lines in. If Ember cannot be reached, the call waits and is tried again after 6 hours.

## Comparison

Each model marked private lines in all 21 readable calls (about 9,000 sentences), 40 at a time with 6 lines of context on
either side. The session read the lines that any of the first four models marked, and lists of unmarked lines (every one with a
word such as "doctor", "salary" or "fired", plus 170 at random). It then labelled 106 lines as clearly private (health, faith,
family, pay, jobs, one person's work) and 17 as mild (praise, small personal remarks).

| Model | Clearly private missed (of 106) | Mild missed (of 17) | Cost for 21 calls |
|---|---:|---:|---:|
| **Muse Ember 1.1** (two runs) | 0, 0 | 0, 0 | $0.07 |
| GLM-5.3 Flash | 0 | 3 | $0.03 |
| DeepSeek V4.1 Flash 1214 | 1 | 0 | $0.06 |
| Mistral 5 Flash | 3 | 2 | $0.04 |

Liquid D1.3 Ultra, the decision model, was dropped after reading its marks: judging single lines, it missed the short
replies inside private stretches. It cost $0.14. GPT-6 Luna could not run on the zero-retention route.

## The finished code, on the text it will read

The shipped code then ran on the cleaned text of the same 21 calls, three times with Ember and twice with GLM.

| Share of private words | Ember | GLM |
|---|---|---|
| The three calls known to be private | 15% to 52% | 12% to 62% |
| Highest of the other 18 | 9.6% | 8.7% |

The 11% limit leaves out exactly the three known calls in all five runs. Of 15 labelled lines that can be traced in the
18 calls that are kept, Ember left 1, 0 and 0, and GLM 3 and 7. The one Ember left was a mild remark.

## Limits

- The labels are not independent: they come mostly from lines the first four models marked. Private talk that every model and
  the word list missed would not show here.
- The limit was chosen on the same calls it is measured on. The gap between 9.6% and 12.3% is narrow, so a new call
  near the limit can go either way. Its private lines are still removed.
- It removes some harmless work talk, such as thanks or how somebody learned a tool. That is the cheaper mistake.
- One labeller (Claude Opus 5.6), no staff check. All calls are in English.
- Routes: OpenRouter with zero retention and data collection denied, low reasoning.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-24-meeting-private-talk.zip`, SHA-256 starts `b0d28525f2f300f3`. It holds private calls, so it stays private.
