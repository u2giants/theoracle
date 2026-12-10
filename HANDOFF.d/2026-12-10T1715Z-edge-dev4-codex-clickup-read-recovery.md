---
issue: 768
status: BLOCKED
owner: Codex chat 01a260d1 on edge-dev4
---

# ClickUp attachment recovery after the table reader stall

## 0. Business decisions

None at this point. The existing Sonnet vision seat accepted a synthetic image with the configured production credential and positive capacity. Preserve it. Release only after all in-flight jobs finish. Use the existing function-assignment operation and keep an explicit empty classification visible until there is evidence for a category.

## 1. Application

Oracle reads ClickUp evidence so employees can ask questions about company work. The [Oracle repository](https://github.com/u2giants/theoracle) owns the Python reader. The [Brain service](https://oracle-brain.designflow.app/health) runs in Coolify and stores its attachments and read state in Supabase.

## 2. Objective

Continue [issue #768](https://github.com/u2giants/theoracle/issues/768) after the [collection sweep](https://github.com/u2giants/theoracle/issues/768#issuecomment-7576542972). Release the reader repairs, retry only failed reads for active ready attachments without chunks, run the existing assignment operation, and publish read-only counts. Collection is complete. Start from the [recovery plan STATUS](https://github.com/u2giants/theoracle/blob/main/plan_clickup_content_recovery.md).

## 3. Current state

- [PDF and Illustrator fix #1237](https://github.com/u2giants/theoracle/pull/1237) is live. The current running image [contains that fix](https://github.com/u2giants/theoracle/commit/53c693e13e77eaa31b6394448dd2a3bebaf9c56b). Earlier targeted retries verified both formats.
- [Attachment concurrency limit #1241](https://github.com/u2giants/theoracle/pull/1241) is merged, and [the image is published](https://github.com/u2giants/theoracle/actions/runs/48599151161). All 1,500 Brain tests passed locally. The [release attempt](https://github.com/u2giants/theoracle/issues/768#issuecomment-7593983041) ended with four running jobs. The old image still serves. Health and undrain were verified, and the release slot was freed.
- [Table chunking fix](https://github.com/u2giants/theoracle/commit/c35298db627576d2689e45f6ad02a0db8aaeb747) is pushed on the [follow-up branch](https://github.com/u2giants/theoracle/tree/codex/advance-attachment-table-reads). It has no PR and is not merged or live. The regression failed on the old code and passed on the fix. All 33 reader tests passed. A private replay of the live stalled workbook finished with 6,909 chunks in 2.12 seconds on the repaired reader. The old reader did not finish and its local reproduction was stopped.
- 123 scoped reread requests were accepted across three batches. The latest counts were 2,563 of 16,654 ready attachments with chunks (15.39%), zero duplicate active provider sources, zero orphan active parent links, and two ready ClickUp chunks without a function row. Both gaps have an explicit empty classifier result after the assignment-only pass. A bulk recovery coordinator is not running.

## 4. Failed attempts

A host-confirmed out-of-memory kill interrupted larger rereads at 11:44 AM EST on December 10, 2026. The service restarted and resumed. A release drain at 12:00 PM EST left four live jobs running after the bounded drain window. No new image was pinned or deployed. The service was undrained at 12:06 PM EST and the slot was returned.

GitHub returned HTTP 500 during follow-up PR creation through the CLI and REST API. The connector also returned an internal error. GitHub could compare the pushed branch with main and showed it was one commit ahead. The in-app browser showed the compare page but was signed out. The GitHub status page reported no incident when checked.

The existing assignment-only job completed. Repeating it does not overwrite an explicit empty classifier result. It only assigns eligible unclassified chunks.

## 5. Root causes and evidence

The old PDF reader failed under concurrent PDFium calls even with valid, checksum-matching bytes. [PR #1237](https://github.com/u2giants/theoracle/pull/1237) serialized PDFium access without serializing provider calls.

The [table packing fix](https://github.com/u2giants/theoracle/commit/c35298db627576d2689e45f6ad02a0db8aaeb747) addresses a separate loop. If the next row cannot fit and the overlap includes the full current chunk, the old loop restarts at the same row and accumulates identical output. The new cursor always advances. The host kernel identified the Brain's Python process as the victim of the earlier out-of-memory event. The table loop was reproduced separately on the live stalled workbook. Attribution of the earlier host kill to that one workbook remains unproven.

A synthetic image returned HTTP 200 twice using the configured runtime credential. The provider reported 13,000 requests per minute. Some image retries still exceed size or pixel limits. Keep those failures visible.

## 6. Next steps

1. Recheck [the follow-up comparison](https://github.com/u2giants/theoracle/compare/main...codex/advance-attachment-table-reads). Check for an existing PR before retrying creation. Open and merge the tested fix through a PR. Confirm the new immutable image includes both reader repairs.
2. Check the current release slot on [#768](https://github.com/u2giants/theoracle/issues/768). Check live drain and running jobs. The worksheet read cannot finish under the old code when it reaches the loop. The documented release procedure requires zero live in-flight jobs. A natural restart may free the stuck worker after orphan requeue completes. Observe recovery without adding pressure. Follow the [deployment procedure](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md), claim the slot, drain, wait for zero, pin and deploy the exact image, confirm health and its running version, then undrain. Verify work resumes and post “Released.” If the drain cannot reach zero or deployment fails, always verify undrain and return the slot.
3. Confirm the configured vision seat using the authenticated model route and test the same production key with a synthetic image. Start with a small batch of previously failed PDF, Illustrator and vision files. Use the [per-source reread endpoint](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/api/sources.py#L793). Select by latest failed read job, active ready attachment, and no chunks. Exclude concurrent jobs and keep accepted source identifiers private. Verify chunks and service stability before increasing batch volume. Do not use the global retry-all route.
4. Use the [ClickUp content recovery endpoint](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/api/intake.py#L507) with assignment enabled and Docs, files and fields refresh disabled. Verify zero unassigned ready chunks or report any remaining explicit empty classifications and the input needed to resolve them.
5. Post counts only on [#768](https://github.com/u2giants/theoracle/issues/768). Measure the share of ready attachments with chunks, unassigned ready chunks, duplicate active provider sources, and active parent links whose source is absent or retracted. Report retries that finish without readable content. Keep the live-proof checkbox open until acceptance passes.

## 7. Constraints

Use one read-only production connection at a time and keep polling light. Set the read-only connection option and confirm it inside each transaction with SET TRANSACTION READ ONLY and SHOW transaction_read_only. The session pooler is capped at 15 clients. Perform recovery writes only through the existing Brain routes. Post no names, attachment titles, source identifiers, ClickUp URLs or evidence excerpts on GitHub. A previous release stayed drained for 11 hours, so verify undrain even after a failed attempt.

## 8. Access

The [prior access handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-09T1632Z-edge-dev-antigravity-clickup-content-followup.md#8-access-and-environment) lists the 1Password references in vibe_coding. Use a protected process to inject credentials. The Coolify observer can read health metadata but masks runtime values. For a direct provider probe, filter the configured runtime Anthropic variable inside the protected process and send only a synthetic image. Verify the running image with the Coolify application and an authenticated read-only container inspection.

## 9. Remaining risk

The bulk backlog has not been retried. The previous attempt stopped after the memory event and a targeted follow-up. The 400, 413 and pixel-cap groups may remain unreadable after retry. The exact function categories of the two empty classifications remain unproven. Keep those gaps and the final counts on the same issue.

