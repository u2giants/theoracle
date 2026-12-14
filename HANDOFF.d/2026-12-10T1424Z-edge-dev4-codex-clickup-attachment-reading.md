---
issue: 768
status: OPEN
owner: Codex chat 01a2603c on edge-dev4
---

# ClickUp attachment reading follow-up

The full collection sweep is complete. The PDF fix is merged and the immutable Brain image is published for `9ca5cea2a5ef7a77c5e6017dbd9ae194bc3d025b`. Follow the latest signed release receipt on [issue #768](https://github.com/u2giants/theoracle/issues/768) for its production state.

The read-only baseline was 2,461 of 16,654 ready attachments with chunks (14.78%). The active links check found zero duplicates and zero orphan links. The assignment-only recovery reduced missing chunk assignments from 34 to 2. The next session owns live proof for the remaining reads and needs the image-reading decision on #768.

## Next work

1. Open [issue #768](https://github.com/u2giants/theoracle/issues/768) and read [the attachment recovery plan](../plan_clickup_content_recovery.md) STATUS. Collection is complete. The [Track A count](https://github.com/u2giants/theoracle/issues/768#issuecomment-7576542972) is the pre-recovery baseline.
2. Confirm the configured vision seat through the authenticated Brain models route. Confirm the real provider accepts one synthetic image with a positive request limit before queuing affected files. The production Anthropic key authenticates and the configured Sonnet model returned HTTP 429 with a request limit of 0. The key has Haiku-only access. Preserve the incumbent quality rule and the existing provider capability. The decision about restoring Sonnet capacity was put to Albert.
3. Use the existing authenticated per-source reread endpoint for only failed active ready attachment sources without chunks. Start with a small mixed canary of PDF, PDF-compatible Illustrator and image files, then pace further batches using completion, provider limits and brain health. Do not use the unscoped retry-all route. Use read-only SQL to select and reconcile sources, and no manual production SQL writes. Confirm transaction read-only inside each session because the pooler did not propagate the connection startup option. Keep production pooler use light.
4. Check uncategorized ready ClickUp chunks through the existing ClickUp content recovery assignment-only mode. It cleared 32 gaps. Two PDF chunks retained explicit empty classifier decisions. The assignment path intentionally keeps those decisions and the source-level fallback does not assign chunks. Resolve those two with a supported categorization decision rather than deleting successful classifier records or fabricating labels.
5. Post counts only on issue #768: ready attachments with chunks, zero duplicate active provider sources, zero orphan parent links and remaining assignment gaps. Keep the issue's attachment live-proof item open until the accepted coverage is verified. Keep ClickUp document names, excerpts, users, URLs and source identifiers out of GitHub.

## Verified diagnosis

[PR #1237](https://github.com/u2giants/theoracle/pull/1237) covers the PDF reader fix. All 16 sampled failed attachments had valid PDF bytes and matched the stored checksum, including Illustrator samples. Eight failed samples produced chunks in isolated reads with synthetic vision responses. The old reader failed 148 of 300 concurrent fixture reads and the fixed reader passed all 300. Local Brain tests passed (1,496) and GitHub Brain CI passed. The PDFium lock covers reading, date extraction and oversized attachment intake while allowing other reads during remote vision calls. Vision failures now retain their own error message. Further local checks on 197 failed file reads found all required vision. The open recovery depends on actual vision execution.

## Access

Use the access references in [the previous ClickUp follow-up, section 8](https://github.com/u2giants/theoracle/blob/9b03292a/HANDOFF.d/2026-12-09T1632Z-edge-dev-antigravity-clickup-content-followup.md#8-access-and-environment) and [the release instructions](../docs/deployment.md). Claim the Brain release slot on #768 before draining. Verify health after deployment and always verify undrain before clearing the slot or ending work.
