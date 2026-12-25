# Does the report check miss private text in a report? (#1921, 2026-12-25)

Question: before report text is stored, do the two questions already used on new
messages and files catch private talk and one person's pay (Q126, Q157)?

Line question: `apps/brain/brain/prompts/private_messages.md`, Muse Ember, low effort
(provider name `muse-ember`). Money lines: the paper check's choices on the Decisions
seat, `liquid/d1.3-ultra`. 40 real written reports (388 lines), read only, with invented
lines planted among them; real text was not kept.

| Planted line | Line question missed |
|---|---|
| Health, family, pay, hiring, discipline, blame, praise, doubt, legal, password | 0 of 31 |
| Firing told as a change of contact | 0 of 3 (2 of 6 in an earlier run) |
| What a freelancer charges | 2 of 6 (4 of 6 in an earlier run) |
| Ordinary business, wrongly flagged | 0 of 40 |

On real lines the line question flagged 1 or 2 of 388, in one report.

| Money lines, invented (10 private, 10 business) | Missed | Wrongly flagged |
|---|---|---|
| Pay question alone | 1 | 1 |
| Paper choice of pay, one freelancer's bill, or business | 0 | 1 |

Adopted: the line question, then the second row on every line that speaks of money.
The wrong flag is POP's own commission stated with its amount; that line is left out.

Measure again on real reports before changing a prompt, a seat or its model.
