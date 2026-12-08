---
summary: Counts-only proof of ClickUp task reading and status-path coverage in Oracle production, measured 2026-12-07.
kind: proof
status: current
read-when: Checking whether Oracle reads ClickUp tasks and their status paths completely (issue 768, step 4).
---

# ClickUp read and path proof

Measured read-only against Oracle production on 2026-12-07 at about 10:00 PM EST. Counts only. [Oracle issue #768](https://github.com/u2giants/theoracle/issues/768)

## Task headers and reading

- `cmap.source` origin `clickup`: 13,058 task sources covering 12,995 unique ClickUp task ids (63 tasks have two source rows).
- Reference: the original ClickUp task group verified on 2026-12-04 holds 13,299 unique tasks ([2026-12-04 proof](2026-12-04-clickup-activity-import-verification.md)).
- Read state: 13,002 read, 35 partial, 21 failed. **Read rate 99.57%** (target 98%: met).

## Path events

`cmap.clickup_task_event` by kind:

| Kind | Events | Tasks |
|---|---|---|
| activity | 114,844 | 22,507 |
| history (status timeline) | 49,807 | 13,278 |
| inferred | 34,411 | — |
| webhook (live) | 587 | 117 |

Tasks with at least one event: 22,541.

Flow layer `cmap.process_event` (origin `clickup`, not retracted): 115,254 events, 34,551 with a verified person (20 people).

## Common status paths

Most frequent status-to-status moves in the history timeline (consecutive distinct statuses per task):

| From | To | Moves |
|---|---|---|
| concp subm | concp apprv | 3,018 |
| dsn in work | sku created | 2,892 |
| idea | dsn in work | 2,393 |
| smpl sent lic | prepro apprvd | 2,126 |
| ready to submit | concp subm | 1,692 |
| concp apprv | smpl req | 1,309 |
| prepro apprvd | prod apprv | 1,078 |
| smpl recvd | smpl sent lic | 1,070 |
| idea | dsn int apprv | 992 |
| buyers insight | prod creation | 891 |
| smpl req | smpl sent lic | 863 |
| dsn int apprv | concp subm | 718 |
| smpl req | smpl recvd | 687 |
| prod creation | ready to submit | 666 |

Main route: idea → design in work → SKU created; concept submitted → concept approved → sample requested → sample sent to licensor → pre-production approved → production approved.

Side routes (rework and branches): concept approved with comments (384), needs revision → revisions (332), needs revision → concept resubmitted (266), revisions → ready to submit (254) or concept resubmitted (253), design internal approval → needs revision (197), ready to submit → revisions (185).

## Limits

- Per-list and per-space breakdown is not included: only 1,124 flow events carry a list name, too few to split paths by list honestly.
- About 65,600 activity steps by former staff appear only as deactivated ClickUp accounts; naming them waits on the owner (see #768).
