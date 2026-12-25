---
summary: "Live proof for phases D to J of the Oracle repair plan (#520), 2026-12-25: what was seen working, and what failed live and was fixed."
kind: proof
status: open
read-when: checking live evidence for a phase D to J step of the repair plan, or what is still unproven
---

# Phases D to J, seen live (repair plan)

Live proof for [plan_oracle_repair_and_consultant_upgrade.md](../../../plan_oracle_repair_and_consultant_upgrade.md)
(issue #520). Checked on the live site and with read-only queries on December 24 and 25, 2026 (EST), on brain release `b5593585` and later.

| Step | Seen live |
|---|---|
| D4 | 258 of 259 stored flows understood, 100 of them repeated processes; none rests only on sources older than 18 months, so none is marked. |
| E5 | `/map/flow` lists the processes by stage, each with steps, sources and the number of steps with nobody named. |
| F1 | 184 open gaps in 12 kinds after the daily job of December 24, 11:51 PM EST. |
| F6 | `/map/coverage` shows a score for all 13 functions; about 2.2 seconds. |
| G4 | "Wrong", "Out of date" and "Something is missing" stand under every answer. No employee has used them yet. |
| H4 | Two questions in one conversation are stored together, with whether each was answered. |
| I1, I2 | `/map/insights` shows 60 weak points and recurring problems from company sources. |
| I3 | `/map/recommendations` shows options, what to try first, the measure, owner, finish date and status. |
| I6 | Three job pages opened in 1.7 to 4.4 seconds, each step with its sources. |
| J1 | `/map/metrics` shows five months of order entry to invoice. |
| J2 | "How many days does it take from order entry to invoice, month by month?" gave the five stored values, each with its month and "ColdLion order history". |

## What the live check found wrong

- **Weak points (I1, F1).** Of 13 lines saying people do not follow a written rule, nearly all compared statements about different things. 124 of 127 stored disagreements cited nothing about the disagreement. Fixed in PR 2367; the comparison is in [the bake-off record](../../../evals/bakeoffs/2026-12-25-rule-against-practice.md).
- **Follow-up questions (H4).** "Which of those months was the slowest?" found nothing, because only those words were searched. Fixed in PR 2379.
- **Unknown questions (H2).** All of the last 25 answers, December 23 to 25, skipped at least one search for lack of time. An answer cut short is never counted as unknown, so no question becomes a gap. This waits on search speed (#1920).
