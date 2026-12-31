---
summary: "The description writer with and without the number of times each name is used: with it, rare narrow names no longer replace common ones, so the counts and two short rules stay."
kind: decision
status: current
read-when: changing how the brain chooses the name or writes the description of an entry (entity_describe.md)
---

# Names with counts for the description writer (2026-12-31)

The writer got the spellings of an entry as an alphabetical list without counts and was asked for "the best
full name". Of 61 entries written again on December 31, three got a worse name, one of them a spelling used
once among 86. Tracking: [#520](https://github.com/u2giants/theoracle/issues/520). The release owner asked for
the comparison and set the bar; there is one model.

## Decision

**The list shows how often each name is used, and two rules are added to `entity_describe.md`:** the name must
fit everything described, and a description leaves out opinions about a person.
Rejected without a run: "the most frequent spelling wins". It would replace good full names by a bare code or a short form.

## Sample and truth

- The 61 entries above and 70 drawn at random from the entries waiting for a new description. Each with the
  names and quotes the writer would get, read from the live database once and frozen.
- Truth: the session that wrote the rules judged each pair without being told which side was which. No human judged.
- Bar: correct the three known names, spoil no good one, keep the facts as good.

Muse Ember 1.1 (`meta/muse-ember-1.1`) on OpenRouter, low effort, temperature 0, 16,000 tokens at most, no host chosen.
The live writer uses the same model and settings at Meta directly.

## Results

| | Run 1 | Run 2 |
| --- | --- | --- |
| Names the same as with the old prompt, of 131 | 94 | 96 |
| New name better | 12 | 13 |
| Old name better | 1 | 2 |
| Different, equally good | 24 | 20 |
| Known worse names corrected, of 3 | 3 | 3 |

- The three cases where the old name was better are different entries and mild: a shorter wording of a rule, a
  name without the company it belongs to, and another common wording of the same issue. None names a different thing.
- Descriptions, 40 pairs of run 1: 32 equal, 4 better with the new prompt, 4 with the old one. No false statement seen.
- Numbers and codes in all 131 descriptions of run 1: every one is in the quotes; one was rounded.
- A quote with a complaint about a person, six tries each: the old prompt repeated it in 2, the new one in none.
- The new prompt against itself: 16 of 131 names differ between the runs, apart from capitals. A common name's
  mentions are read in no set order; ordering them would read all of them, so that stays as it is.
- Errors: 0. Cost in all $0.14, about $0.36 per 1,000 for either prompt. Time per call was not recorded.

## Limits

- The judge wrote the rules and knew the three worse names, so for those the judgement was not blind.
- The complaint was tested on one entry only.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-31-names-with-counts.zip`: 15 files, SHA-256 starts `a2634226608d0638`.
Holds company text; kept out of this repository.
