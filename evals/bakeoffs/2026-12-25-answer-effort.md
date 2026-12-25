---
summary: "Answer writing with Haiku 5.5 at today's thinking effort against low: low is faster and cheaper, with no measurable difference in expected points covered; it declines slightly more often and cites less."
kind: proof
status: current
read-when: changing the thinking effort, route or model of the answer writer, or looking at why answering is slow
---

# Thinking effort of the answer writer (2026-12-25)

Tracking issue: [#1920](https://github.com/u2giants/theoracle/issues/1920). The release coordinator asked for the
test; the choice of setting is the owner's. Nothing live was changed.

## Why

The answer model call was the largest part of an answer's time. Today's calls go through
Anthropic's OpenAI-compatible endpoint, which ignores the effort setting and reports no
thinking. The default on Haiku 5.5 is `medium`. Five saved prompts sent through the native
Messages API at today's setting showed that 60% to 74% of the billed output was thinking,
which the answer never uses.

## Sample and truth

- 20 stored evaluation questions, chosen by hash of the question id. 19 expect points (58
  points in all); 1 expects the answer to decline.
- Each question's first answer prompt was saved once and sent unchanged to both settings.
  Retrieval and the sentence check ran through the real pipeline against the live database,
  read only.
- 2 runs per setting, 80 answers. The evaluation grader judged each answer without being
  told the setting.

## Setups

- `claude-haiku-5-5`, `anthropic-direct`, native `/v1/messages`.
- **Today:** no `thinking` or `output_config` sent (effort `medium`).
- **Low:** `thinking: {type: "adaptive"}`, `output_config: {effort: "low"}`.
- Grader and sentence check: Muse Ember 1.1, falling back to OpenRouter.

## Results

| Measure (40 answers each) | Today | Low |
| --- | --- | --- |
| Expected points covered | 38 of 116 | 37 of 116 |
| Contradicted points | 7 | 6 |
| Answers with every point and no contradiction | 3 of 38 | 4 of 38 |
| Share of supported sentences | 0.69 | 0.64 |
| Flagged as not answering | 27 | 30 |
| Citations per answer | 4.6 | 3.5 |
| Declined when it should | 2 of 2 | 2 of 2 |
| Model call, median seconds | 18.5 | 12.6 |
| Model call, p95 seconds | 38.7 | 24.3 |
| Output tokens per call (thinking) | 5,086 (3,887) | 3,269 (2,217) |
| Cost per 1,000 answers, answer model | $4.48 | $3.57 |
| Errors | 0 | 0 |

Stability: points covered were 18 then 20 at today's setting, and 14 then 23 at low. The
difference between two runs of one setting is larger than the difference between settings.
Per question, 12 of the 19 scored the same number of points under both.

## Straitly

The native call with the effort setting also works on Straitly, the fallback route. On two
prompts, output fell from 2,674 to 892 and from 3,317 to 2,399 tokens. Straitly does not
report the thinking token count.

## Limits

- Coverage is low under both settings, and many answers were flagged as not answering. The
  saved prompts were built while the live database was under load and some searches timed
  out. This compares the two settings; it does not measure how good answers are.
- 20 questions cannot show a difference of a few points. The higher decline count and fewer
  citations at low are worth watching if it is adopted.
- One decline question only.

## To adopt low

The answer call has to use the native Messages API on both routes, because the
OpenAI-compatible endpoint ignores the setting. That is a code change and has not been made.

## Evidence archive

`Dropbox/ai/bake-offs/oracle/2026-12-25-answer-effort.zip`, 11 files, SHA-256
`bfc5cca9aa524046…`. It holds the scripts, saved prompts, answers, scores and logs. Total
spend was under $1.
