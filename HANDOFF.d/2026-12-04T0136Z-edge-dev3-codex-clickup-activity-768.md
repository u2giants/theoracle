---
summary: Resume ClickUp activity capture and production verification for Oracle issue 768.
kind: handoff
status: OPEN
read-when: Continuing the historical ClickUp activity import or verifying its coverage.
issue: 768
owner: codex/768-clickup-activity-handoff
---

# ClickUp activity in Oracle

## 0. Business decisions only the owner can make

None. Albert asked for every observable task history, a counts-only verification page and an issue update. The larger verified task count changes the denominator, and the original 13,299 should still be reported for comparison when its saved cohort can be matched.

## 1. What Oracle does

Oracle builds a company map from work systems. This import stores task activity as dated path steps in [Oracle Brain](https://oracle-brain.designflow.app/health). The application is governed by the [repository guide](https://github.com/u2giants/theoracle/blob/main/AGENTS.md) and [deployment rules](https://github.com/u2giants/theoracle/blob/main/docs/agents/13-deployment.md).

## 2. Objective

For [issue #768](https://github.com/u2giants/theoracle/issues/768), read task creation, status changes, list moves, and changes in assignments from the Activity panel in Albert’s signed-in Chrome. Record the actor, displayed time, and before and after values when the source provides them. Store the records through the Oracle application. Finish the original at-least-98% requirement and account for every remaining history or genuinely unavailable source record. Merge a counts-only verification page and post a signed completion comment on the same issue.

## 3. State at closeout

- [PR #908](https://github.com/u2giants/theoracle/pull/908) and [PR #909](https://github.com/u2giants/theoracle/pull/909) merged. The application route, migration and local PostgreSQL tests passed. The [production release receipt](https://github.com/u2giants/theoracle/issues/768#issuecomment-7383503365) confirms health and an undrained worker. Subsequent releases retained and used the endpoint.
- The verified source cohort is **22,535** distinct accessible ClickUp tasks. Oracle’s initial **13,303** task headers were in this cohort. The protected capture ledger passed its integrity check at **13,695** attempted, **11,852** complete, **1,843** incomplete and **8,840** untouched.
- A read-only production verification matched all **63,085** events from **11,626** complete histories, without missing or mismatched rows or key collisions. In that snapshot, **57** uncertain partial rows across **21** tasks remained held. The remaining ledger progress and any interrupted send require a fresh check. No full coverage page or completion post exists.
- Implementation is pushed, merged and live. The operation is paused for handover. The first pass, retries, final verification page and completion comment remain open. The [issue](https://github.com/u2giants/theoracle/issues/768) holds the unfinished work.

## 4. Approaches that did not work

ClickUp’s Enterprise audit endpoint returned a plan entitlement error. Time in Status is prospective from its activation. Browser network discovery found a cross-origin request hydrating already identified history rows, without establishing a usable request to enumerate each task’s full history. An iframe-based pilot was slower. A separate popup benchmark was refused and remains closed. Browser navigation to a local file was refused. The normal explicitly configured private HTTP capture form worked after the restart.

Parallel browser contexts increased contention. Six task tabs in one browser context once worked, but post-restart calls sometimes reached the time limit. Three tabs with one form and a three-task packet were verified. Rotating multiple form tabs concurrently after a shared tab changed partitions caused overlap. A late click acknowledgement once lost the visible receipt even though the entire packet was present in the durable ledger. At closeout, a separate three-task packet had an uncertain click and the saved ledger had no corresponding new transaction. Reconcile before attempting it again.

## 5. Findings

The initial smaller denominator came from a short page with an explicit nonterminal marker. Two complete workspace orderings and the per-list union gave the verified total. The [pagination fix](https://github.com/u2giants/theoracle/pull/909) guards the distinction.

[Oracle’s activity implementation](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/clickup_path.py) keeps retries idempotent. [Migration 056](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/sql/056_clickup_activity.sql) adds the activity kind. The app does not require an Oracle header to record a path for a source task.

A full reading requires an exhausted Activity panel with continuous overlap, a creation event matching the independently verified source minute, and supported relevant events with actors. ClickUp’s displayed minute is the recorded precision. A creation match alone cannot prove a full history. The capture recognizes list moves shown as two list labels. Display-name suffix variants can represent the same person, but mixed prior partial observations may leave uncertain multiplicity. Save unaffected observations separately and preserve uncertain rows for comparison. Existing rows remain as stored.

## 6. Exact next steps

1. Use the same authorized machine, edge-dev3. Locate the owner-only Oracle issue 768 capture bundle in the user’s local state using the folder name **oracle-768-clickup-activity**. Read its private resume runbook. On a different machine, transfer the bundle only through an authorized owner-private channel before proceeding. Recovery is verified when the saved SQLite ledger reports the counts in section 3 or strictly newer coherent counts and passes its integrity check.
2. Check whether any prior publisher or browser process survived. Use one writer. Open only Albert’s established signed-in Chrome profile through supported browser tooling and connect to the approved private HTTP form. Compare the durable task count and exact receipts with the pending packet before retry. A normal re-click is valid only if no transaction committed and the retained packet matches the next exact IDs. If the form or tab is gone, re-read those pending IDs. Confirm a new transaction for exactly one packet before scaling. Reject stale browser receipts and stop on a true discrepancy.
3. Resume the first pass, rotating partitions with one form and one writer. The stable recovery mode is three tabs with three IDs in one packet, with at least 450 ms between navigation starts. Use a larger proven packet only when actual browser-call timing stays within the working limit. Run the approved 1Password app publisher in bounded windows and recheck app health on a release interruption. First pass is proven when every census task was attempted and all eligible observations are acknowledged or independently matched in Oracle.
4. Use the saved retry selector and protected metadata hints. Distinguish archive or parent navigation, genuine older-page traversal, parser exceptions, and conflicting variants. Only 215 of an earlier 269 timeout or access exceptions were shown to be archived or subtasks. The official archive-search pilot found a matching result but did not prove a full Activity read. Confirm the original task and Activity before accepting any retry. Review genuine source limitations explicitly.
5. Run the prepared final metadata census freshness check and capture additions in the fixed closing window. Independently compare a coherent final capture snapshot against production using a read-only transaction. Report coverage with stored activity, status changes, histories traced to source creation, incomplete and untouched tasks, and any proven source limitations. Publish counts only in the verification PR and signed [issue #768](https://github.com/u2giants/theoracle/issues/768) comment. The import is finished when the agreed coverage, counts-only merge and signed comment are all verified. Keep the broader issue open for unrelated work.

## 7. Constraints

Use Chrome’s supported UI fallback. Keep secrets in 1Password and never export Chrome’s credentials or put the Oracle token into the browser. Write to Oracle only through its admin app route. Keep source records, task identifiers, personal names and titles out of GitHub. No changes to the OpenRouter guardrail, no edits to ClickUp, and no direct database writes. Leave live verification open on issue #768. Follow the existing branch and release rules.

## 8. Access and environment

Use Albert’s established Chrome account and the Oracle Brain credential already held in the **vibe_coding** 1Password vault through the approved 1Password runner. The protected owner bundle contains the receipts, cohort, helpers and exact procedure. PostgreSQL inspection is read-only through the documented Oracle session pooler. The public issue and this handoff carry aggregate evidence only.

## 9. Risks and open questions

Repeated browser and desktop disconnects can leave a click outcome uncertain. Distinguish an upload count from raw database rows and qualified complete histories. Activity may omit rapid status transitions and may conceal archived or inaccessible tasks. The remaining suffix variants and source exceptions require independent evidence before claiming full coverage. After first pass, reconcile the added-task census and document any proven omissions without substituting inferred events for observed ones.
