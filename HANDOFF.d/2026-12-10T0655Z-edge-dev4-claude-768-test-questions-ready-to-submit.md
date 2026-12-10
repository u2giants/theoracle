---
issue: 768
status: OPEN
repo: u2giants/theoracle
owner: next session that picks up "768 test questions" (task 4 of the #768 coordinator handoff)
---

# Oracle #768: the 21 new test questions are ready to submit, waiting on unread email/Teams under 2%

Written 1:55 AM EST 2026-12-10 by Claude Code (Opus 5.5), session "768 test questions" (side session of the #768 coordinator), machine edge-dev4. No code changed in this session. Commits: none, except this file.

This file continues:
- https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-08T2210Z-edge-dev4-claude-768-test-questions-and-pipeline-speed.md
- https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-06T1955Z-edge-dev3-claude-768-test-questions-and-proofs.md

Both stay in place. Their next step (submitting the questions) is still not done, so the successor rule (AGENTS.md §3a) does not allow deleting them yet. The session that submits the questions retires both of them and this file in the same commit, after carrying their later steps (#546 recall, Haiku batch note, authority proof, flex status line) forward.

## 0. Owner decisions (Albert only)

None open for this task.

Settled. Do NOT re-ask:
- 2026-12-03 8:30 PM EST, Albert: "i want to redo the test questions after the system has a better idea of what's going on. which means processing all the emails and teams chats that are coming in as well as the clickup activity" (https://github.com/u2giants/theoracle/issues/768#issuecomment-7397910657). This is why submission waits for unread email/Teams under about 2%.
- 2026-12-09, Albert, on changing the licensing approver: "maybe in the future, but for now, leave [the current approver]". The licensing approver stays as is (names are kept out of the repo). Do not run `PUT /eval/approvers`.

## 1. What this is

Oracle (https://github.com/u2giants/theoracle) is POP Creations' company brain. It reads email, Teams, ClickUp and documents and answers staff questions. Eval ("test") questions live in `cmap.eval_question` and are managed only through the brain's routes in https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/api/eval.py and the page https://oracle.designflow.app/map/eval. Each question belongs to a department (`function_id`, plus `division` for Product Design & Development). Only that department's named approver can approve it.

## 2. Goal and done-when

Goal: replace the 45 old, unapproved test questions with 21 new per-department questions about the idea-to-customer flow, so approvers can review them.

Done when:
1. `/map/eval` shows the 21 new questions, each under its department, and 0 of the old 45 remain live.
2. Counts (added, removed, live after) are posted signed on https://github.com/u2giants/theoracle/issues/768 . Counts only, no question text.
3. Albert is told, in one short plain line, that the approver note can go out.

## 3. Current state (1:47 AM EST 2026-12-10, verified)

- **Not submitted.** Unread email/Teams (`cmap.source`, origin `email`/`teams_chat`, `read_state` not `read`/`skipped`): **3,019 of 30,332 (10.0%)**. Target: under 2%.
- Progress so far: 22.7% at 4:34 PM EST 12-09 → 13.8% at 8:24 PM EST → 10.0% at 1:47 AM EST 12-10.
- The pipeline stall was found and fixed by side session "768 unstick relations" (PRs #1174, #1199, #1214, #1222, #1225, all merged and live in brain image `25a58745`, released 1:46 AM EST 12-10). Nearly all remaining unread sources wait on a queued `relations` job. Only 8 relations workers run (`BRAIN_RELATIONS_WORKERS=8`). The coordinator ruled to keep it at 8 until the brain crash-restarts are fixed. The crash work has its own handoff: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T0538Z-edge-dev4-claude-768-brain-crashes.md
- From about 12:30 AM EST, 8 very long email threads go first and run alone. Unread may stay flat for an hour or two, then fall faster as small threads are bundled 15 per job.
- **Old questions:** 45 live, 0 approved, none has a department.
- **Submission dry run passed** against the live brain at 4:40 PM EST 12-09: "live before: 45 approved: 0 / dry run: would add 21 and remove 45".

## 4. Where the private material is (never on GitHub)

On edge-dev4 only, Albert's Windows user profile:
- Drafts: `ai-private\oracle-768\768-question-drafts.json` (backup `768-question-drafts.bak-0410.json`). JSON keys: `_note`, `departments`, and `questions` (21 items, each with `dept`, `question`, `expected_points` holding 4–5 points). Department counts: pdd_licensed 5, production 5, licensing 4, logistics 4, pdd_generic 3. The production and logistics questions are in Simplified Chinese.
- Submission script: `submit768.py` in the coordinator's side-session-notes folder for session `local_385f9da3-46ad-443a-b967-bba7e4b17c9a` (under Albert's `AppData\Local\Claude-Data\...\side-session-notes\`), with status notes in `task4-test-questions.md` beside it. If that folder is gone, rebuild the script from section 5. It is about 60 lines.
- The old-45 export is written by the script into `ai-private\oracle-768\` as `768-old-questions-export-<UTC>.json`.

Never put the drafts, the export, or any email text on GitHub, in an issue, or in a PR.

## 5. Exact next steps

1. Re-measure (read-only, Supabase MCP or the session pooler):
   `SELECT count(*) FILTER (WHERE read_state NOT IN ('read','skipped')) unread, count(*) total FROM cmap.source WHERE origin IN ('email','teams_chat')`
   If unread/total is 2% or more, post the count on #768 and stop. Never hold or wait more than 30 minutes without re-checking progress. If it stays flat for more than an hour, look at the relations queue: `cmap.job` with kind `relations`, state queued/running.
2. If under 2%: check that `GET https://oracle-brain.designflow.app/worker/drain` shows `draining:false`. Use header `x-brain-token` from 1Password vault `vibe_coding`, item id `4lm6bpl7bc25lqne4meumwcd2a`, field `BRAIN_SHARED_TOKEN`; the item title contains parentheses, which break `op://` references, so use the id. Inject it only via `op_run` env.
3. Dry run, then run it for real (add `--go`):
   `uv run --with httpx python submit768.py <drafts.json> <ai-private\oracle-768 folder> e0968007-7276-46fb-8abd-25baa108f112 [--go]`
   with env `T=op://vibe_coding/4lm6bpl7bc25lqne4meumwcd2a/BRAIN_SHARED_TOKEN`.
   - `x-user-id` must be an **auth user id** (`public.employee_identities.auth_user_id`), not `public.employees.id`. The value above is the admin's auth id (verified 12-09). Using an employee id returns 403 "no active employee".
   - What the script does: it saves `GET /eval/questions` to the export file. It adds each draft with `POST /eval/questions` (admin), sending `question`, `expected_points`, `function_id` and `division`. Then it removes each old unapproved question with `DELETE /eval/questions/{id}`, and prints counts.
   - Department ids (`cmap.function`, verified 12-09): Product Design & Development `1cb20efa-7ab5-46ba-bcd7-5bc5b6f95ac2` (division `Licensed` for pdd_licensed, `Generic` for pdd_generic); Licensing `d813ee89-b6dd-4e31-b6ea-52d6ab43f88e`; Production & Quality `1a594fa2-233a-4273-8e0c-5e95fe13f1c6`; Logistics & Shipping `409232bb-4eeb-4996-89b6-0e846ed27c38`.
4. Verify on https://oracle.designflow.app/map/eval (or `GET /eval/questions`): 21 live, each with its department, and 0 of the old 45.
5. Post counts signed on #768. Then tell Albert, in one line, that the approver note can go out.
6. Retire this file and both predecessors (successor rule), carrying their remaining steps forward: #546 recall scoring, the Haiku batch note, the authority proof, and the flex status line (see the 12-06 file, §4 steps 2–5).

## 6. Traps and what failed

- **"Retire" does not work on the old 45.** `POST /eval/questions/{id}/retire` requires the department's approver and returns 409 "question has no department" for all 45 (https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/api/eval.py, `_require_approver`). The app path that works is admin `DELETE` of an unapproved question (`_may_change`), after the export. Past eval runs keep their own copy, so nothing is lost.
- `/eval/drafts` (POST) is a different thing. It queues the `eval_draft` job that turns correction notes into drafts. It does NOT take a list of questions. Use `POST /eval/questions`.
- The drafts JSON names a licensing approver in its `departments` note. Ignore that: approvers come from `cmap.eval_approver`, and Albert said to keep the current one.
- `x-user-id` with an employee id gives 403. Use the auth id.
- `TZ=America/New_York date` does not work in Git Bash on Windows. EST = UTC minus 5.
- `$AI_GH_SIGNATURE` was empty on edge-dev4. Sign comments by hand: `Posted by Claude (Opus 5.5) session "<name>" on edge-dev4.`

## 7. Related

- Stall and rate history: https://github.com/u2giants/theoracle/issues/768#issuecomment-7566550829 and the "768 unstick relations" comments after it.
- Approver rules: https://github.com/u2giants/theoracle/blob/main/docs/verification/context-layer-step-5-5-eval-approvers.md

## Next-session prompt

```
Repo: u2giants/theoracle (Albert Hazan's Oracle company brain). Fresh worktree off main; read AGENTS.md first.
Read HANDOFF.d/2026-12-10T0655Z-edge-dev4-claude-768-test-questions-ready-to-submit.md (https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T0655Z-edge-dev4-claude-768-test-questions-ready-to-submit.md), then the two older test-questions files it names.
Issue: https://github.com/u2giants/theoracle/issues/768
Goal: once unread email/Teams is under 2%, submit the 21 drafted test questions (private file on edge-dev4 only), remove the old 45 through the app's routes after exporting them, verify on /map/eval, post counts on #768, and tell Albert the approver note can go out.
First: re-measure unread (read-only, §5 step 1). If 2% or more, post the count on #768 and stop; no wait over 30 minutes. Must run on edge-dev4 (the drafts live only there). Licensing approver stays as is (Albert, 12-09: keep the current one). Never put draft or email text on GitHub. 120 words max to Albert, plain words, times in EST.
```
