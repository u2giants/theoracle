# Handoff — #768 ClickUp role follow-ups (former-staff roles applied)

Issue: https://github.com/u2giants/theoracle/issues/768 · Proof post: https://github.com/u2giants/theoracle/issues/768#issuecomment-7563264742
Written 2:33 PM EST 2026-12-09 by Claude Code (Opus 5.5) on edge-dev4. Do not name people in GitHub posts; counts only.

## 1. Goal
Credit every ClickUp step to the person's ROLE while keeping the person id (owner ruling: "for learning the process, look at role instead").

## 2. Done (verified live at 2:31 PM EST)
- Albert gave roles (chat, 2:24 PM EST): Sarbani = Head Licensed Designer, Steve = Licensed Designer, Rodrigo = Licensed Creative Director, Tanisha = generic Designer. Adam Dweck is NOT former staff: current employee, "head of sales".
- Written to `public.employees.role` (department Design) for the 4 disabled records, matched by email; only rows with an empty role were touched.
- Ran `lift_person_roles` under the entity write lock (4 inserted), then the ClickUp actors-only refresh.
- The linker had merged the alias `licensed designer` into the generic Role entity "Designer" (`9a91e017-ed0f-49d5-add7-90bf43c6cd2f`). I created Role entity "Licensed Designer" (`f8a34875-8a0c-4b5e-9b1a-97eb229ccaa0`) and moved only that alias to it. To undo, point the alias back at the old id.
- Counts: 114,439 steps; 44,395 with person; 40,408 with role (was 23,125); 10 roles; 3,987 person-without-role (was 21,326).

## 3. Open items
A. **Re-run the ClickUp actors-only refresh after 2:58 PM EST Dec 9** and confirm Steve's 859 steps still show "Licensed Designer". I set them directly in SQL because the projection's catalog cache (`CATALOG_TTL_SECONDS = 1800` in https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/clickup_projection.py#L1640) still held "Designer". A refresh with a stale cache would revert them until the cache expires. Done when the query in §6 shows 859 steps under Licensed Designer after a refresh.
B. **Adam Dweck's 63 ClickUp steps have no role.** He has `employees.role = 'VP Sales'` and `employee_flags.job_title = 'President of Sales'`, and is active. Albert calls him "head of sales". Likely the ClickUp Person entity "Adam Dweck" isn't matched to his directory record in `_directory_candidates` (https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/resolve/roles.py#L62). Check `cmap.person_role_map` for his entity first. Ask Albert which title is right only if the directory titles disagree in a way that matters. Done when his 63 steps carry a role.
C. **Durable lesson to document** (not yet in docs): after any role change, the ClickUp refresh needs a fresh catalog (wait 30 min or restart/clear). Add one line to https://github.com/u2giants/theoracle/blob/main/docs/verification/context-layer-step-3-1-role-lifting.md.
D. Linking (resolve) speed: separate session; Albert has the prompt. Not this handoff's work.

## 4. How to run things
- DB writes: 1Password `op://vibe_coding/qcuyabwseaptvuzvtjejffi2ou/oracle_session_pooler` via op_run (the Supabase MCP is read-only).
- Refresh: `POST https://oracle-brain.designflow.app/intake/clickup/process-project` `{"actors_only":true,"limit":200,"after":<next_after>}`, paging until `next_after` is null. Headers `x-brain-token` (`op://vibe_coding/4lm6bpl7bc25lqne4meumwcd2a/BRAIN_SHARED_TOKEN`) and `x-user-id` = an admin user id. Takes about 2 min.
- Lifting: `brain.resolve.roles.lift_person_roles(conn)` after `brain.db.lock_entity_writes(conn)`, then commit. The directory sync also does this every ~15 min, but it can wait a long time on the lock.

## 5. Tried and failed
- Supabase MCP UPDATE: refused (read-only transaction).
- The second refresh right after the alias split changed nothing (stale catalog cache).

## 6. Verify
```sql
select p.canonical_name, r.canonical_name role, count(*) from cmap.process_event pe
join cmap.entity p on p.id=pe.actor_person_entity_id left join cmap.entity r on r.id=pe.actor_role_entity_id
where pe.origin='clickup' and pe.retracted_at is null and pe.actor_role_entity_id is null group by 1,2 order by 3 desc;
```

## 7. Risks
Moving the alias means future mentions of "licensed designer" link to the new role. Mentions already linked to "Designer" stay there.

## 8. Not touched
No code changes. No release.

## 9. Retention
Delete this file when A, B and C are done and posted on #768.
