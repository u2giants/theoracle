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

## Second wording, same day

The first live scan with the new wording stored four gaps, all wrong. One set requests for sample exemptions against
concept submissions; three set "outside teams do not know the guidelines" against a rule about rejected concepts. The
prompt now asks for one and the same act in both statements. Same model, 47 pairs, twice each.

| Pairs | Right answer | First new wording said gap (run 1, run 2) | Second wording said gap |
|---|---|---:|---:|
| 4 stored by the live scan, all wrongly | no gap | 1, 2 | 0, 0 |
| 4 made up, two different acts or a lack of knowledge | no gap | 1, 1 | 0, 0 |
| The 31 pairs above that are no gap | no gap | 0, 0 | 0, 0 |
| The 8 made-up broken rules | gap | 8, 8 | 8, 8 |

Limits: no real broken rule was on record, so those 8 are made up and plain. Only one model was tried.

Raw verdicts and the script are in `Dropbox/ai/bake-offs/theoracle/2026-12-25-rule-against-practice.zip`, those of the second wording in
`2026-12-25-rule-against-practice-2.zip` beside it.
