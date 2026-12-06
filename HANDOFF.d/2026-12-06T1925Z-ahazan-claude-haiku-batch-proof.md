# Handoff — prove background Haiku runs through Anthropic batch (#768)

## 1. Goal
Owner direction (2026-12-02 2:29 PM EST): every non-live Luna/Haiku call uses batch pricing. Remaining: live proof that a real background brain job sent Haiku work through the Anthropic Message Batches API.

## 2. Done
- PR https://github.com/u2giants/theoracle/pull/887 merged (53db5648): background Anthropic calls go through `brain/anthropic_batch.py` (30-minute cap, fallback to a normal call with a warning). Luna background calls already use the OpenAI flex tier (#886); relations and intake gate use native OpenAI batches.
- Live: brain main 0f350456 (includes 53db5648) since 2026-12-02 6:07 PM EST.
- Live settings checked: batch switches default on; OpenAI and Anthropic direct keys set in Coolify.
- Direct check of the shipped client with the live Anthropic key (2026-12-03): 1 batch, 1 succeeded, 182 s.
- Status comment: https://github.com/u2giants/theoracle/issues/768#issuecomment-7385178443

## 3. Not done
No real brain job has produced an Anthropic batch: 0 batches since release (rechecked 2026-12-06 2:25 PM EST).

## 4. Why blocked
Only the `answer` seat is Haiku. Background paths to it: interview tick (question translation), follow-ups/profile in interview jobs, and the `evaluate` job. Interview jobs have not run for days. `evaluate` fails: 0 of 45 eval questions approved; the admin service user is not a designated approver (15/15 approve calls returned 403). Coordinator ruled: do not ask approvers.

## 5. Tried and failed
- POST /eval/run: existing queued job fails "no eval questions".
- Approving seed questions via admin route: 403 by design (Step 5.5 owner ruling). Do not bypass.

## 6. Next action
When an interview tick or approved-question eval run happens, list Anthropic batches created after 2026-12-02T23:07Z (GET https://api.anthropic.com/v1/messages/batches with the Coolify `ANTHROPIC_API_KEY`), record counts only (batches, succeeded, errored), and check brain logs for `(batch)` caller labels vs `Anthropic batch failed` warnings.

## 7. Done when
A counts-only verification note under docs/verification/ shows ≥1 brain-created Anthropic batch succeeded after release, merged, plus a signed #768 comment. Then delete this file.

## 8. Risks
Batches can take minutes; interview translation waits up to 30 minutes before falling back. If that delays tick sends noticeably, consider exempting `interview_tick` (owner decision).

## 9. References
- https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/anthropic_batch.py
- https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/llm.py
- https://github.com/u2giants/theoracle/issues/768
