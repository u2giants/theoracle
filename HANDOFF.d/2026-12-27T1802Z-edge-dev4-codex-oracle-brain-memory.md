---
issue: 2901
status: BLOCKED
owner: codex/2901-oracle-brain-memory
summary: Evidence and release blocker for measuring and limiting Oracle Brain memory.
kind: handoff
read-when: Resuming the Oracle Brain memory limit in issue 2901.
---

# Oracle Brain memory limit

## 0. Business decisions

None. The release restriction is technical.

## 1. Application

[The Oracle](https://github.com/u2giants/theoracle) answers employee questions and processes company sources. Its Python Brain runs alongside PopDAM search on the same server. Coolify owns the application deployment.

## 2. Goal

[Issue 2901](https://github.com/u2giants/theoracle/issues/2901) asks for a hard limit above the Brain's normal peak, with enough available host memory for neighboring services to release. A restart or out-of-memory kill during ordinary work would fail acceptance.

## 3. Current state

Reviewed the latest Oracle main at [324241f8](https://github.com/u2giants/theoracle/commit/324241f80058e70a0c3d8eeaf7dc9fc8ecb272c2). The [Brain service definition](https://github.com/u2giants/theoracle/blob/324241f80058e70a0c3d8eeaf7dc9fc8ecb272c2/apps/brain/deploy/compose.coolify.yaml) has no Brain memory limit. This branch carries the handoff only. Production remains untouched. Issue 2901 is open.

## 4. What stopped progress

The infrastructure task declaration and infrastructure check passed. The production gate replied:

> STOP. "production" is forbidden for the protected class "infrastructure" in u2giants/theoracle.
> A protected forbidden action has no reviewer-approval and no acknowledge path outside its closed owner release.

No live container sampling, application restart, or production configuration change followed the refusal. The same-task knowledge recovery check separately returned "invalid recovery identity"; the repository brief did return verified pointers.

## 5. Recorded evidence

- [Issue 2901](https://github.com/u2giants/theoracle/issues/2901) records 13–14.5 GB of container use on a 31 GB host and 4.8 GB available after loading a new search-service copy. That snapshot gives neither the Brain's regular peak nor a verified host reserve target. The theory that swap caused search timeouts remains unproven.
- [Issue 1251](https://github.com/u2giants/theoracle/issues/1251) records 23.07 GiB during a pathological spreadsheet reader loop. The issue documents its fix and a successful live retry. Exclude that incident from normal peak sizing.
- [Issue 2771](https://github.com/u2giants/theoracle/issues/2771) identifies a whole-map scan that can retain a large working set. [Issue 2282](https://github.com/u2giants/theoracle/issues/2282) documents name-vector and message reloads after restart. The memory effect of each still needs attribution on the running version.
- [PopDAM issue 2670](https://github.com/u2giants/popdam3/issues/2670) records typed search recovering before the keep-warm release. Work here must not change PopDAM or assume the keep-warm result proves host headroom.

## 6. Resume and acceptance

1. The Oracle release coordinator must route production work through the documented closed owner release path. Keep the refusal in force until the authorized path permits action. Confirm current deployment version and scope against fresh main.
2. Use approved telemetry covering a representative cycle, including cold-start cache rebuild, the full contradictions scan, and overlapping routine intake and answer traffic. Record effective Brain limit, current and peak container memory, working-set and reclaimable-cache split, memory-limit and OOM events, host available memory and swap pressure, and neighboring service startup headroom. Correlate with actual jobs and running image. Success is a measured normal peak and a supported host reserve, both with units and collection window recorded.
3. Choose a cap above the measured peak with headroom for ordinary variability and below the maximum the host can support alongside the other services. If there is no overlap, keep the cap unset and record the evidence on issue 2901. Verify the application definition renders the intended constraint in Coolify. Open an Oracle pull request and keep the cap application-scoped.
4. Follow the [Brain release procedure](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md#brain-service). Coordinate with the active Oracle release owner and the [PopDAM release board](https://github.com/u2giants/popdam3/issues/2053). Record the current image and application settings for rollback. Drain the Brain and wait for running jobs to finish, verify healthy deployment and the effective container limit, then undrain and confirm jobs resume.
5. Repeat the measurements across normal peak work. Verify the cap stays above usage, OOM and restart counters do not increase, and the host has the measured reserve required for a neighboring service release. Capture a successful neighboring release and healthy search. If the cap interrupts normal work or capacity is inadequate, restore the prior application configuration through the approved release route and leave the issue open.

- [ ] live proof

## 7. Boundaries

Oracle application settings belong in Oracle and Coolify. No direct host edits. The [Oracle developer guide](https://github.com/u2giants/theoracle/blob/main/AGENTS.md) controls the branch, pull request, and host boundary. The [PopDAM coordinator handoff](https://github.com/u2giants/popdam3/blob/main/HANDOFF.d/2026-12-27T1550Z-al8960ofc-claude-close-nested-best-practices.md#7-constraints-and-gotchas) controls cross-service release coordination. The repositories are public; keep private telemetry details and credentials out.

## 8. Access

No credentials were used or encountered. The approved Brain and Coolify access is described in the [Brain release procedure](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md#brain-service).

## 9. Open work

Peak and reserve measurements, cap sizing, implementation, authorized release, and live acceptance are open on [issue 2901](https://github.com/u2giants/theoracle/issues/2901). Assign the work to the Oracle release coordinator through the existing issue. Close the issue only after all live acceptance checks pass.
