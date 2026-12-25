---
summary: "Why Muse Ember answered nothing on wide, almost blank table rows, and which setting fixes it: leave out blank columns; use minimal effort only for the second try."
kind: decision
status: current
read-when: changing the first-reading model, its reasoning effort or how table rows are sent to it
---

# Reading wide, almost blank table rows (2026-12-25)

Tracking issue: [#2324](https://github.com/u2giants/theoracle/issues/2324). The session chose what to compare; the reading model did not change.

## Decision

1. **Leave out table columns that are blank or a formula error in every row** before the model sees them ([#2382](https://github.com/u2giants/theoracle/pull/2382)).
2. **Use minimal effort only for the second try**, after an empty reply that stopped at the token limit ([#2384](https://github.com/u2giants/theoracle/pull/2384)). The backup model stays the third step.
3. **Normal reading stays at low effort.** Minimal found fewer names here and was tested on no other kind of text.

## Results

27 different rows, one try each, 16,000-token limit. "Names" counts all names returned.

| Model and input | Answered | Usable reply | Names | Output tokens | Cost |
|---|---:|---:|---:|---:|---:|
| Muse Ember 1.1, low, row as it was | 0 | 0 | 0 | 432,000 | $0.151 |
| Muse Ember 1.1, minimal, row as it was | 21 | 21 | 67 | 111,638 | $0.040 |
| **Muse Ember 1.1, low, blank columns left out** | 25 | 25 | 115 | 97,117 | $0.035 |
| Muse Ember 1.1, minimal, blank columns left out | 27 | 27 | 84 | 22,169 | $0.009 |
| GLM-5.3 Flash, low, row as it was | 27 | 25 | 101 | 77,201 | $0.021 |
| GLM-5.3 Flash, low, blank columns left out | 27 | 26 | 95 | 32,081 | $0.010 |

Every empty reply had spent all 16,000 tokens on hidden reasoning. Of all names, one (GLM, row as it was) was not in its row.
The two rows still empty at low effort list about 60 column names, so nothing can be left out there.

**Live check:** 55 failed passages were read again before this change, with the backup model as the last step, and none stayed failed.
After the release none of 249 failed passages in 47 sources stayed failed; some were cleared by the table sampling rule without a model call.

## Method and limits

- **Sample:** the 27 distinct texts behind 55 failed passages of three spreadsheets, all in English. Names, codes and numbers were replaced with invented ones; the shape of the rows was kept.
- **Truth:** none was labelled. A name counts as supported when it stands in the row, so the table shows no recall or precision.
- **Routes:** OpenRouter. Muse Ember was pinned to Meta; GLM ran on any host that does not collect data. Production calls Meta directly.
- **One run each**, so stability was not measured. Latency was not recorded.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-25-blank-table-rows.zip`: 5 files, SHA-256 starts `7d3e57bb16cc340a`.
