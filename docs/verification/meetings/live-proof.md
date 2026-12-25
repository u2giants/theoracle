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
| 5. A Recall.ai recording is listed, not ingested | ➖ closed (owner, Q113, 2026-12-24) | See "Recorder" below. The brain side is covered by `test_recall_transcript_is_listed_not_ingested` |

## Recorder

Read from Recall.ai's own records, 2026-12-24 (its `bot` list, workspace key, read-only): the recorder has joined 7
meetings ever, the last on 2026-06-23. No recording has ever reached Oracle through this route.

A new recording may not arrive either. `apps/web/lib/recall-cmap.ts` acts on `transcript.done` or `bot.done`, but
`createRecallLiveBot` subscribes each recorder to `transcript.data` only, and
[Recall's guide](https://docs.recall.ai/docs/bot-real-time-transcription) has `transcript.done` set up as a webhook in its
dashboard. `docs/deployment.md` says none is expected there. Not checked: what the dashboard holds today.

Teams meetings that Microsoft transcribes do not need the recorder; the hourly collection lists them.

## Fluff removal

Production, read-only checks, 2026-12-25 (plan row 2.2, owner Q113). After the release at 2:47 AM EST the hourly
`meeting_sweep` filled `cleaned_text` for all 21 transcripts that have text, with no `clean_error`. The last was written by
3:57 AM EST. The cleaned copies keep 85% of the characters on average (66% to 93%), and none is empty. `raw_text` did not
change: one checksum over all 21 was the same before and after. The model comparison is in
[evals/bakeoffs/2026-12-24-meeting-fluff.md](../../../evals/bakeoffs/2026-12-24-meeting-fluff.md).

## Permissions

Oracle's Microsoft app (`8a8695bd`) lost both transcript permissions on 2026-12-14. The owner approved
restoring them on 2026-12-24 (Q60), and both came back at 5:11 PM EST with no other permission changed. They are now
also declared in the app registration, so a later admin consent keeps them.

Proof of the failure alarm: the run queued 3:43 PM EST failed and named both missing permissions.
