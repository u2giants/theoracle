---
summary: "Live proof that Teams meeting transcripts reach Oracle's meeting list (#593)."
kind: proof
status: active
read-when: checking evidence that meeting transcripts are collected and listed in production
---

# Meeting transcripts: live proof

Production, read-only checks, 2026-12-24. The owner narrowed this work on 2026-11-24 to a list with a
one-paragraph summary, so the Ingest and Skip artifacts of plan step 3.1 are not needed.

| Step 3.1 item | State | Evidence |
|---|---|---|
| 1. A real meeting is collected | ✅ | The `meeting_sweep` queued 5:14 PM EST finished 5:41 PM EST and listed a meeting held 2026-12-22 (source kind `graph`, state `new`). It is the first new meeting listed since 2026-12-04 |
| 2. The list shows it with a summary | ✅ | The new row has a summary. The page itself was opened on the live site earlier the same day: 26 transcripts, newest first |
| 3. Ingest | ➖ not needed | Owner scope, 2026-11-24 |
| 4. Skip | ➖ not needed | Owner scope, 2026-11-24 |
| 5. A Recall.ai recording is listed, not ingested | 🟨 not yet seen live | Live since 3:26 PM EST; no meeting has been recorded since. Covered by `test_recall_transcript_is_listed_not_ingested` |

## Permissions

Oracle's Microsoft app (`8a8695bd`) lost both transcript permissions on 2026-12-14. The owner approved
restoring them on 2026-12-24 (Q60), and both came back at 5:11 PM EST with no other permission changed. They are now
also declared in the app registration, so a later admin consent keeps them.

Proof of the failure alarm: the run queued 3:43 PM EST failed and named both missing permissions.
