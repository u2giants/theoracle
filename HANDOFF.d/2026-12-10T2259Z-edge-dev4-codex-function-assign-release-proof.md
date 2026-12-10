---
summary: "Oracle function assignment timeout fix merged and published. Production release and a completed job remain open on #768."
kind: handoff
issue: 768
status: OPEN
owner: codex/01a26215
read-when: "Releasing or verifying the Oracle function assignment timeout fix."
---

# Oracle function assignment timeout release and proof

## 0. Business decisions for the owner

None. Albert requested a committed branch, PR, live proof, and wrap-up. The production action in scope is the documented Oracle release. Queue order and direct invocation outside the normal product controls were outside this work.

## 1. What this application is

[The Oracle](https://github.com/u2giants/theoracle) organizes POP Creations company knowledge. Its Brain worker assigns business functions to sources, chunks and entities. The standalone `function_assign` job writes the entity rollup and reports its terminal state in `cmap.job`.

## 2. Task and acceptance

Address the standalone job's database timeout in [#768](https://github.com/u2giants/theoracle/issues/768). The [child handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T2152Z-edge-dev4-claude-function-assign-timeout.md) and [coordinator handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T2205Z-edge-dev4-claude-close-nested-768-role-followups.md) document the original scope. Complete when a standalone function assignment finishes as `done` after the fix is released, with counts-only proof posted on #768.

## 3. Current state

- [#1292](https://github.com/u2giants/theoracle/pull/1292) passed Brain CI and merged as [c86b9973](https://github.com/u2giants/theoracle/commit/c86b9973cf51272c62f0c8c1fad6d970ee97e5d4). The [exact Brain image](https://github.com/u2giants/theoracle/actions/runs/48665685422) is published. A [published descendant](https://github.com/u2giants/theoracle/actions/runs/48665765818) at [169f9470](https://github.com/u2giants/theoracle/commit/169f9470ab80e6cd53ef0329c99916f7eaa53ef7) also includes #1293. A combined release was [requested on #768](https://github.com/u2giants/theoracle/issues/768#issuecomment-7603105457).
- The [previous production release](https://github.com/u2giants/theoracle/issues/768#issuecomment-7602961498) on c2ca7df3 was healthy and undrained after our attempt. Our [release and workstream claims were released](https://github.com/u2giants/theoracle/issues/768#issuecomment-7603306782). The candidate pin and deployment are still pending.
- Latest acceptance snapshot at release abort: one timeout failure, one queued job, zero fresh completions. The queue had 1,790 older eligible main-lane jobs. #768 carries an unchecked live-proof item.

## 4. Attempts and dead ends

- The eight-minute drain dropped from over 100 active rows to three, then held with two classifications and one intake job. Undraining restored active work from 3 to 59, and the old image and service health were rechecked. No pin or restart occurred.
- After workers resumed, both original classifications stayed active. Their persisted flat outputs were unchanged across almost five minutes of observations, at 254 of 6,909 and 1,871 of 9,217 chunks. The classification jobs were about 16 minutes old and intake about 18 minutes old at the recheck. Recent successful runs of both job kinds exceed 30 minutes. The deployed handlers have individual request timeouts and no overall job deadline.
- The available [retry endpoint](https://github.com/u2giants/theoracle/blob/169f9470ab80e6cd53ef0329c99916f7eaa53ef7/apps/brain/brain/api/sources.py#L889) retries unrelated failed work and skips work with an already queued equivalent. The normal worker orders this job after the older queue. No targeted product rerun or priority control was found.

## 5. Findings and verification

- A project-scoped Supabase Management API log query recorded [one timeout in the entity rollup INSERT](https://github.com/u2giants/theoracle/issues/768#issuecomment-7602945493) during the failed job window. The read-only SQL plan scanned the entire mention table for the aggregate. Successful job statements observed beforehand took 6–33 seconds. The production role reported a two-minute SQL statement timeout.
- [The fix](https://github.com/u2giants/theoracle/blob/c86b9973cf51272c62f0c8c1fad6d970ee97e5d4/apps/brain/brain/function_assign.py) streams the aggregate once using a named cursor, inserts up to 5,000 rows per statement, and keeps the delete and inserts in the original transaction. Admin rows survive as before.
- All 13 focused tests passed against isolated Postgres. The [isolated scale run](https://github.com/u2giants/theoracle/pull/1292#issuecomment-7602886057) wrote 335,001 assignments for 111,667 synthetic entities in 3.45 seconds under the two-minute statement limit.

## 6. Exact next steps

1. Read the newest comments on [#768](https://github.com/u2giants/theoracle/issues/768), the live pin, and health before claiming anything. If a published descendant of c86b9973 is already live, go to step 3. Otherwise confirm the currently active release owner and the previously long-running job kinds before claiming the slot. Continue once the slot is free and a release window is feasible.
2. Follow [Oracle Brain release](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md#brain-service) under the deployment gate. Wait for zero active jobs before pinning or restarting. Use a published image containing #1292 and any independently coordinated changes. A release succeeds when the full tag is verified, the deployment finishes healthy, the drain survives the restart, and the worker is then undrained and processing. Return processing to normal and release the slot if an attempt cannot proceed.
3. Under the database-read gate, select only counts and timestamps from `cmap.job` for `kind = 'function_assign'`. Require a `state = 'done'` row whose start is after the verified release. Observe the existing queued job through normal processing. If there is no timely product-supported path, update the same unchecked proof item with counts and constraints.
4. Post the counts-only live proof on #768, which stays open for unrelated work. After proof, carry forward the older live merge check (first owner-approved real merge) and any diagnostic notes that exist only in the child handoff. Verify both predecessor commits are on main and the successor conditions in [AGENTS.md](https://github.com/u2giants/theoracle/blob/main/AGENTS.md) before retiring the handoffs together in a docs PR.

## 7. Constraints

One release slot per [#768](https://github.com/u2giants/theoracle/issues/768). Zero live jobs before deployment. Always verify the drain is off when leaving a release slot. Keep proofs counts-only and sign issue updates. Leave ordinary queue history and the two predecessor handoffs intact before live proof.

## 8. Access and environment

Use the Oracle release and database access in section 8 of the [predecessor handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T2152Z-edge-dev4-claude-function-assign-timeout.md) through 1Password protected injection. This chat's default Supabase MCP returned `false` for the Oracle job table presence check. The protected Oracle session-pooler credential on the transaction endpoint verified the intended database read-only. Historical Postgres log evidence used the Supabase CLI Personal Access Token vault item against the exact Oracle project and returned only counts.

## 9. Open risks

The current production image still uses the original rollup. The long-running classifications and intake job can keep the zero-active release gate closed, and the queue can delay the acceptance job independently of release. Root cause for the three long-running jobs was outside the timeout fix scope. Watch their terminal counts before re-draining. The already-merged classification drain fix is present in both candidate images.
