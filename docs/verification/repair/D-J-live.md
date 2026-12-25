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
| H2 | On December 25, 5:15 AM EST a question about the slowest licensor was not fully answered and opened a gap. |
| H4 | Two questions in one conversation are stored together, with whether each was answered. "Which of those months was the slowest?" named the right month in two conversations (December 25, 9:20 AM EST). |
| H5 | Every running job names its process. At the restart of December 25, 1:16 PM EST the three jobs of the old process went back on the queue about 3 minutes later, and no job of the new process was touched. |
| I1, I2 | `/map/insights` shows 60 weak points and recurring problems from company sources. |
| I7 | To-dos from the calls stand on `/map/meetings` with owner and date; one was closed by a later call. A call stored again in a new copy was read again. |
| I3 | `/map/recommendations` shows options, what to try first, the measure, owner, finish date and status. |
| I6 | Three job pages opened in 1.7 to 4.4 seconds, each step with its sources. |
| J1 | `/map/metrics` shows five months of order entry to invoice. |
| J2 | "How many days does it take from order entry to invoice, month by month?" gave the five stored values, each with its month and "ColdLion order history". |

## What the live check found wrong

- **Weak points (I1, F1).** Of 13 lines saying people do not follow a written rule, nearly all compared statements about different things. 124 of 127 stored disagreements cited nothing about the disagreement. Fixed in PR 2367. The first scan after that stored four new ones, also wrong; fixed in PR 2477. After the rebuild of December 25, 9:24 AM EST the page shows none. The comparison is in [the bake-off record](../../../evals/bakeoffs/2026-12-25-rule-against-practice.md).
- **Follow-up questions (H4).** "Which of those months was the slowest?" found nothing, because only those words were searched. Fixed in PR 2379. The answer check then removed the comparison, as no checked sentence allowed it; fixed in PR 2449.
- **Unknown questions (H2).** All of the last 25 answers, December 23 to 25, skipped at least one search for lack of time. An answer cut short is never counted as unknown, so no question became a gap. Search is faster since (#1920) and a gap was opened; some answers still skip a search.
- **Calls (Q115).** Of 27 calls, 18 are used with their private parts left out, 3 mostly private ones are left out, and 6 can no longer be downloaded. One of the 18, added by hand before the filter existed, was filtered afterwards. Every used call was read in full by hand and held no clear private talk.
- **Monthly numbers (J2).** On December 25, 9:19 AM EST the month-by-month question lost its five stored numbers. Open; it belongs to the follow-up of PR 2476.
