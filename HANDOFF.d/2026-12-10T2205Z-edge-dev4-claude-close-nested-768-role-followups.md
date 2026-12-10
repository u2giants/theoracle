# Handoff — close-nested: #768 ClickUp role follow-ups and entity-merge fix

Issue: https://github.com/u2giants/theoracle/issues/768
Written 5:05 PM EST 2026-12-10 by Claude Code (Opus 5.5) on edge-dev4 (close-nested). Counts only on GitHub; never name people.

## 1. Tree closed
- Coordinator session (this one): ClickUp role follow-ups A–C, duplicate head-of-sales Person merge. Done; branch landed via this PR.
- Child session "Entity merge should move links, not drop them": wrapped up; fix merged (https://github.com/u2giants/theoracle/pull/1189), handoff merged (https://github.com/u2giants/theoracle/pull/1277).

## 2. Landed (verified)
- https://github.com/u2giants/theoracle/pull/1159 — role-lifting lesson + retired handoff `2026-12-09T1931Z-…-clickup-role-followups`. The lesson line was later lost from the proof doc by an unrelated edit; this PR re-adds it.
- Live data (proof: https://github.com/u2giants/theoracle/issues/768#issuecomment-7565354191 and #issuecomment-7566414360): Licensed Designer 855/855 steps; head-of-sales 63/63 steps carry VP Sales; the two Person entities merged into one (1,880 mentions; 12 function tags and 1 decision moved first). Backup of the removed entity: scratch JSON on edge-dev4 only (private; not in Git).
- https://github.com/u2giants/theoracle/pull/1189 — `merge_entity` now repoints every reference before deleting. Live since 11:14 AM EST 2026-12-10. Not yet exercised by a real production merge.

## 3. Open tasks
### 3.1 function_assign statement timeout
Owned by the child's handoff; read it verbatim and follow it: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T2152Z-edge-dev4-claude-function-assign-timeout.md
Done-when: a function_assign job reaches `done` in production, posted counts-only on #768. Resume: fresh from main. No dependencies.

## 4. Child handoffs
- https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T2152Z-edge-dev4-claude-function-assign-timeout.md

## 5. Dead ends / lessons
- Session pooler (port 5432) can hit max clients; the transaction pooler (6543) works for psql and psycopg with `prepare_threshold=None`.
- A title correction recorded as a role change (`role_changed_at`) strips the role from all earlier ClickUp steps; clear the stamp for corrections.

## 6. Retention
Delete this file when 3.1 is done (the successor deletes it together with the child's handoff).
