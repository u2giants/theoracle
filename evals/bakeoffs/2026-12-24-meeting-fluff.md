---
summary: "Five cheap models compared on deleting only the fluff from Teams meeting transcripts: Liquid D1.3 Ultra ships with fixed keep-rules; DeepSeek V4.1 Flash scored higher and is the replacement."
kind: decision
status: current
read-when: changing the meeting transcript cleaner, its model or its cutoff
---

# Removing the fluff from meeting transcripts (2026-12-24)

Albert, 2026-12-24 (Q113): "we need to find a way to use a cheap model or decision model to remove the fluff."
Tracking issue: [#593](https://github.com/u2giants/theoracle/issues/593). The session chose the candidates.

## Decision

**Ship Liquid D1.3 Ultra, the decision model Oracle already uses, at a 0.9 cutoff, with four fixed keep-rules.**
Code: `apps/brain/brain/meetings/clean.py`. A sentence is deleted or left word for word; nothing is rewritten.

DeepSeek V4.1 Flash did better: more fluff removed and no work line lost. It was not chosen first because it needs its own
model setting, while the decision seat is already live. Deleting a work line is the costly mistake, and Liquid at 0.9
made one, a vague line. Switch to DeepSeek if too much fluff is left.

## Results

The labelled set is 360 sentences: 124 that must stay, 141 fluff, 95 where either is fine (not scored). Two runs each,
with the keep-rules applied.

| Model | Fluff removed | Work lines lost (of 124) | Refused calls | p50 per call | Cost per 1,000 sentences |
|---|---|---|---:|---:|---:|
| DeepSeek V4.1 Flash 1214 | 79%, 79% | 0, 0 | 0 | 6.5 s for 45 | $0.012 |
| Mistral 5 Flash | 79%, 78% | 3, 1 | 0 | 7.3 s for 45 | $0.011 |
| Hy4 Flash | 72%, 72% | 3, 3 | 0 | 0.8 s for 45 | $0.001 |
| GLM-5.3 Flash | 71%, 70% | 0, 1 | 0 | 2.3 s for 45 | $0.005 |
| **Liquid D1.3 Ultra, 0.9** | 65%, 70% | 1, 1 | 3, 1 | 0.2 s for 5 | $0.010 |

Liquid's refused calls were rate limits, from ten test runs going at once. Those sentences count as fluff missed. At a
0.8 cutoff, before the keep-rules, Liquid lost 5 work lines, and at 0.7 it lost 7.

**Unseen meetings.** Three models then ran on 13 other meetings (3,891 sentences, 24,352 words). Of the 455 longer or
numbered lines that any of them deleted, 110 were drawn at random and read without showing which model deleted them.

| Model | Words removed | Audited deletions | Questionable |
|---|---:|---:|---:|
| DeepSeek V4.1 Flash 1214 | 25.6% | 84 | 0 |
| GLM-5.3 Flash | 22.7% | 73 | 1 |
| Liquid D1.3 Ultra, 0.9 | 15.5% | 39 | 0 |

## Keep-rules

Added after reading the deletions. The code always keeps a sentence that:

1. contains a digit;
2. starts with "no";
3. directly follows a question; or
4. agrees ("okay", "yes") right after another person's sentence, when that sentence is itself kept and has 3 or more words.

Rule 4 matters most: "Yeah, delete it." "Okay." is a promise. Before it, 147 replies like that were deleted across 19
meetings. After it 16 are, none of them a promise or decision about work. The rules cost 10 to 16 points of fluff
removed, mostly one-word replies. They were written after seeing these samples, so the scores are not a fully blind test.

## Hand check of the finished code

The shipped code ran on all 21 transcripts that have text (73,670 words to 64,871, 12% removed).

- **Numbers:** all 536 written in digits are still there, in every transcript.
- **Wording:** every kept sentence is word for word and in order.
- **Deletions read:** in the 19 work meetings, every deleted sentence that was 6 words or longer or had a word for a
  promise, a decision, a day, a month or a spelled-out number (300, before rule 4), and the list of all shorter ones. No
  lost decision, promise, number or date was found, apart from the agreements that rule 4 now keeps.
- **Not read one by one:** the two mostly private calls.

## Method and limits

- **Sample:** 45 sentences in a row from each of 8 meetings, places drawn with a fixed seed, plus two openings and two endings.
  Transcripts are Microsoft's, from the production list. All are in English; Chinese meetings were not tested.
- **Truth:** set by the session (Claude Opus 5.6) before any model ran. One labeller, no staff check.
- **Routes:** OpenRouter with zero retention and data collection denied. Low reasoning for DeepSeek, Mistral and GLM, off
  for Hy4. `liquid/d1.3-ultra` used the decisions endpoint; the others returned a list of line numbers.
- **Calls:** Liquid judged 5 sentences a call on the labelled set and 10 on the unseen meetings. Production uses 10.
- **What it does not do:** it does not remove private talk. In two mostly private calls it left about half of the lines. A
  privacy filter is a separate step.
- **Time:** about 35 seconds for the longest transcript, one call after another (estimated from 0.2 s a call).

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-24-meeting-fluff.zip`: 20 files, SHA-256 starts `36c8f155483644c0`. It holds the raw transcripts, so it stays private.
