---
summary: "Old and new wording of the prompt that decides whether practice differs from a written rule: the new one stops calling agreement a gap and still finds every real gap."
kind: decision
status: current
read-when: changing contradiction_compare.md or the contradictions seat
---

# Rule against practice: when is it a gap? (2026-12-25)

Tracking issue: [#520](https://github.com/u2giants/theoracle/issues/520). The live page of weak points listed 13 cases
under "People do not follow the written rule". In most of them people did follow it, and some summaries said so.

## Decision

**Ship the new wording in `apps/brain/brain/prompts/contradiction_compare.md`.** The old one said a rule and a report are
"a gap even when neither statement is wrong". The new one asks whether what happens does not follow the rule.

## Comparison

GPT-6 Luna, the model on the live `contradictions` seat, judged 39 pairs twice with each wording. The session labelled them.

| Pairs | Right answer | Old wording said gap (run 1, run 2) | New wording said gap |
|---|---|---:|---:|
| 12 stored as a gap, all wrongly | no gap | 7, 7 | 0, 0 |
| 15 stored as same or refinement | no gap | 1, 1 | 0, 0 |
| 4 made up, the rule is followed | no gap | 4, 4 | 0, 0 |
| 8 made up, the rule is broken | gap | 8, 8 | 8, 8 |

Limits: no real broken rule was on record, so those 8 are made up and plain. Only one model was tried.

Raw verdicts and the script are in `Dropbox/ai/bake-offs/theoracle/2026-12-25-rule-against-practice.zip`.
