---
summary: "Ten maintainability fixes are planned as issues 2101 to 2110 and none is started. A coordinator runs one nested Claude Opus 5.6 low-effort session per issue, in the order given here."
kind: handoff
status: OPEN
read-when: "Coordinating or doing any of the maintainability fixes in issues 2101 to 2110."
issue: 2107
owner: claude/maintainability-coordinator-handoff
---

# Maintainability fixes: coordinate one nested session per issue (#2101 to #2110)

Written December 24, 2026, about 4:06 PM EST, on 916-alien. The `issue:` above is [#2107](https://github.com/u2giants/theoracle/issues/2107) because its last two steps finish after every other issue. This file covers all ten; it is finished only when all ten are closed with proof.

## 0. Business decisions only the owner can make

None. Nothing in this workstream needs the owner before it starts.

**Already settled, do not re-ask:**
- Albert asked for this on December 24, 2026, in these words: "give me a prompt for a new session to act as coordinator and have nested opus 5.6 low subsessions fix each". That authorizes starting the nested sessions and doing the ten fixes.
- Oracle may be taken down for a release at any time (Albert, December 22, 2026: "Oracle is not a production system. You can take it down whenever you want."). Never lose data or queued jobs.
- Exhausted direct AI credit is normal. Never ask for a top-up.
- Email sign-in ([#981](https://github.com/u2giants/theoracle/issues/981)) is last on the to-do list. It is not part of this work.

## 1. What this application is

Oracle is the private Company Map of POP Creations, a licensed home-decor company. It reads company email, Teams chats, ClickUp, meetings and order systems, and answers staff questions with quoted evidence. Code: [u2giants/theoracle](https://github.com/u2giants/theoracle), a public repository.

- **Web app:** [apps/web](https://github.com/u2giants/theoracle/tree/main/apps/web), Next.js on Vercel, https://oracle.designflow.app. Vercel deploys every merge to `main`.
- **Brain service:** [apps/brain](https://github.com/u2giants/theoracle/tree/main/apps/brain), Python and FastAPI, on Coolify as `oracle-brain` ([health](https://oracle-brain.designflow.app/health)). A merge builds an image; putting it live is a separate release.
- **Database:** Supabase Postgres, schema `cmap`, which belongs to Oracle alone.

## 2. What we set out to do this session, and why

Albert asked for a review of how easy the code will be to maintain over the long term, with a score, ranked findings, and a plan for each finding filed as an issue. The score was 6 out of 10. Tests are strong and little code is copied, but a few very large functions and files make changes risky, and several safety checks are missing.

The next session coordinates the fixes. It starts one nested session per issue, keeps two sessions out of the same file, hands out the release slot, and checks the proof. It does no fix itself.

## 3. Current state

All ten issues are open. **No fix is started: no branch, pull request, release or claim exists for any of them.** Each issue holds a complete 13-section plan with steps, tests, stop triggers and a launch prompt.

| Order | Issue | What it fixes | Main files | Start when |
|---|---|---|---|---|
| 1 | [#2104](https://github.com/u2giants/theoracle/issues/2104) | Every restart repeats all database setup files | `migrate.py`, `db.py`, `sql/` | now |
| 1 | [#2105](https://github.com/u2giants/theoracle/issues/2105) | Web tests never run automatically | `apps/web`, `pr-check.yml` | now |
| 1 | [#2107](https://github.com/u2giants/theoracle/issues/2107), steps 1 to 3 only | No type or size check | `pyproject.toml`, `brain-ci.yml`, comments in many files | now, and merge it quickly |
| 1 | [#2109](https://github.com/u2giants/theoracle/issues/2109) | The required guide describes deleted code | the quirks guide, `doc-health.yml` | now |
| 1 | [#2101](https://github.com/u2giants/theoracle/issues/2101) | 18 AI calls ignore the backup model | `llm.py`, new `stage_chat.py`, about 25 callers | steps 1 and 2 now; step 3 after #2107 steps 1 to 3 merge |
| 2 | [#2106](https://github.com/u2giants/theoracle/issues/2106) | Five places hide an error | `answer.py`, `seats.py`, `ingest.py`, `db.py`, `shared_ai_store.py`, `route_guard.py` | #2101 and #2104 merged |
| 2 | [#2108](https://github.com/u2giants/theoracle/issues/2108) | Relationship reader is two very long functions | `extract/relations.py` | #2101 merged |
| 3 | [#2110](https://github.com/u2giants/theoracle/issues/2110) | Unused code and settings | small edits in many files, `turbo.json`, `pr-check.yml` | #2105, #2106 and #2108 merged |
| 4 | [#2102](https://github.com/u2giants/theoracle/issues/2102) | Report builder is one 941-line function | `graph/communities.py` | #2110 merged |
| 4 | [#2103](https://github.com/u2giants/theoracle/issues/2103) | One huge file answers every question | `answer/answer.py` | #2101, #2106 and #2110 merged, and no other open pull request edits that file |
| 5 | [#2107](https://github.com/u2giants/theoracle/issues/2107), steps 4 and 5 | Take files off the exemption list | `llm.py`, `llm_batch.py`, `gate.py`, `answer/`, `api/` | everything above merged |

"Merged" is what unlocks the next issue. Live proof can follow in the same session while the next one starts. #2104 and #2107 both add a short passage to the deployment guide; whichever merges second rebases.

**This session's own work:** the ten issues are filed and checked against their sources. This handoff is on `main` once you can read it there. No code changed. The full brain test suite was not run by this session, because this computer had no local Postgres; the automatic runs were passing.

## 4. What did not work

- **Running the full brain suite locally on 916-alien.** It needs Postgres and none was available. Use the automatic run on each pull request, or a computer with Docker.
- **Running the type checker by itself.** It showed 230 mismatches in 49 files because the project's packages were missing. With them (`uv run --with mypy`) it is 323 in 74 of 180. Use the second way.
- **Putting the size rule in the main Ruff settings.** That step runs inside the only check that can block a merge, so old code would have stopped every pull request. The plan uses a separate advisory job.
- **Starting all ten at once.** Ruled out: `answer.py`, `seats.py`, `relations.py` and `communities.py` are each touched by several issues. The table in section 3 is the answer.
- **One long Windows shell command to create files.** It exceeded the length limit twice and nothing ran. Write long files with a file tool.

## 5. Root causes and key findings

The findings and line numbers were taken at commit [c80548dc](https://github.com/u2giants/theoracle/commit/c80548dc). `main` had moved to [9f78f774](https://github.com/u2giants/theoracle/commit/9f78f774) when this was written, so **find code by name, not by line number**. Known differences so far:

- **#2101:** a plain text search found 32 matching call lines at the review commit and 33 now, so one was added. Count again in step 1 and include it.
- **#2103:** `answer.py` grew from 5,089 to 5,164 lines.
- **#2104:** nine setup-file numbers are now used twice (042, 063, 065, 067, 081, 085, 097, 098, 102). The plan says eight and tells the helper to stop when there are more. The lead should list whatever is on `main` at that time and continue. Open pull requests [#2117](https://github.com/u2giants/theoracle/pull/2117) and [#2120](https://github.com/u2giants/theoracle/pull/2120) would repeat 103 and 104.
- **#2109:** the guide keeps changing. Take the section list from `main` on the day, as the plan says.
- [#2089](https://github.com/u2giants/theoracle/pull/2089) and [#2077](https://github.com/u2giants/theoracle/pull/2077), which several plans say to wait for, are merged.

**Open pull requests from other sessions that touch the same files (about 4:05 PM EST, December 24):**

| Pull request | Touches | Affects |
|---|---|---|
| [#2138](https://github.com/u2giants/theoracle/pull/2138), [#2120](https://github.com/u2giants/theoracle/pull/2120) | `answer.py` (also `brain.ts` in #2120) | #2101, #2103, #2105, #2106 |
| [#2137](https://github.com/u2giants/theoracle/pull/2137), [#2129](https://github.com/u2giants/theoracle/pull/2129), [#2117](https://github.com/u2giants/theoracle/pull/2117) | the quirks guide | #2109 |
| [#2129](https://github.com/u2giants/theoracle/pull/2129), [#2132](https://github.com/u2giants/theoracle/pull/2132) | `apps/web/package.json`; `brain-ci.yml` in #2132 | #2105, #2107 |
| [#2128](https://github.com/u2giants/theoracle/pull/2128) | `ingest.py`, new setup files 106 and 107 | #2104, #2106 |
| [#2126](https://github.com/u2giants/theoracle/pull/2126), [#2135](https://github.com/u2giants/theoracle/pull/2135) | `extract/flat.py` | #2101 |
| [#2042](https://github.com/u2giants/theoracle/pull/2042) (draft) | `__main__.py`, setup file 095 | #2104 |

Check this list again before starting each session. Do not edit, merge or close those pull requests; rebase onto `main` after they merge.

## 6. Exact next steps

1. **Check the ground.** Read [AGENTS.md](https://github.com/u2giants/theoracle/blob/main/AGENTS.md), this file, the ten issues and the open pull requests. Look for another Oracle coordinator or release owner in the session list and in recent comments on [#768](https://github.com/u2giants/theoracle/issues/768) and [#520](https://github.com/u2giants/theoracle/issues/520). *You'll know it worked when* you can name who holds the Brain release slot, or show that nobody does.
2. **Start the five order-1 sessions.** One nested session per issue, model `claude-opus-5-6`, effort `low`, each in its own worktree cut from current `main`. Give each the brief below. *You'll know it worked when* each start returned a session id and the linked list shows five running.
3. **Start each later session as soon as its "Start when" is met.** Verify the merge on GitHub first. Do not wait for a whole group to finish. *You'll know it worked when* the new session is running and no two running sessions edit the same file.
4. **Hand out the release slot.** One Brain release at a time, following "Release steps" in [docs/deployment.md](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md). Combine merged fixes into one release when you can. Release #2104 early, because its proof needs a second ordinary release afterwards. *You'll know it worked when* health is good, the live version matches the released commit, and `GET /worker/drain` shows `"draining": false`.
5. **Check each result yourself.** Read the merged change and the proof on the issue. A session's own report is not proof. Close the issue only when every item in its "Definition of done" has evidence a reader can open. *You'll know it worked when* the issue is closed with a link to that evidence.
6. **Resume #2107 for steps 4 and 5** in its original session, after the others merge. *You'll know it worked when* the files named in its step 4 are off the exemption list and the check is green.
7. **Finish.** When all ten are closed, delete this file in the last change and give Albert a short plain result. *You'll know it worked when* all ten issues show closed and this file is gone from `main`.

### Brief for each nested session

Give each session this text with the issue number filled in, plus its "Start when" note from section 3:

> You own GitHub issue #N in u2giants/theoracle, and only that issue. Read AGENTS.md, then the whole issue; it is your plan. Then read section 5 of the coordinator handoff for what changed since it was written. Line numbers are from commit c80548dc, so find code by name. Do the `lead-only` steps yourself. Give `helper-ok` steps to your own tool's smaller model (Claude Haiku, high effort), never a full-strength model, and check its work. Work in your own worktree, declare the task class with `ai-task-gates`, and open small pull requests. Merge your own once every check has finished and none failed. Never merge on red. Touch only the files your plan names; if you need another, ask the coordinator first. Ask the coordinator for the release slot before any drain or deploy. Never put secrets, employee names, real file names or company data in the public repository. Post proof on the issue, signed with `$AI_GH_SIGNATURE`. Report to the coordinator only when finished, blocked, or needing a decision or the release slot.

## 7. Constraints and gotchas in force

- The coordinator does no fix work, and never lets two running sessions edit the same file.
- The coordinator must itself run on Opus 5.6: a nested session cannot use a more expensive model family or a higher effort than the session that starts it.
- Never push to `main`. Use a branch and a pull request. The AI merges; Albert does not.
- Only "brain tests" is a required check. The merge command will go past any other failure, so read every result first.
- Anything touching a `.sql` file is class `shared-db` for `ai-task-gates` and needs an explicit `--base`. Schema `cmap` is Oracle's own, so the shared-database claim process does not apply. Workflow files are class `deployment`.
- Source changes need `--business-evidence` or a recorded `--technical-only` reason when shipping.
- Production scripts never use the session pooler (port 5432). Read through the Supabase connection and write in transaction mode (port 6543).
- #2102 must not change report content hashes, or every report is rewritten at real cost. #2103 must not weaken who may see which source. #2101 must never let quality grading fall back to a different model.
- SQL numbers 100 to 109 are reserved for the repair program ([#520](https://github.com/u2giants/theoracle/issues/520)).
- Never run blocking loops over about two minutes; messages from the coordinator arrive only between tool calls. Nothing may hold work for more than 30 minutes.
- If a nested session stops before finishing, keep its branch and restart from its last pushed commit.

## 8. Access and environment

- GitHub: `gh` is signed in as `u2giants`. Sign posts with `$AI_GH_SIGNATURE`.
- Secrets are in the 1Password vault `vibe_coding`; never print a value. See [credentials and environment](https://github.com/u2giants/theoracle/blob/main/docs/agents/12-credentials-and-environment.md).
- In the closing session on 916-alien, the `supabase-oracle` connection failed to start. Check it before planning any live database proof; the general Supabase connector was listed as available but was not tried.
- #2105 step 5 needs an administrator signed in to https://oracle.designflow.app. Look for an existing sign-in in the browser first.
- On 916-alien, `TZ=America/New_York date` in Git Bash prints GMT. Use PowerShell time-zone conversion for EST.

## 9. Open questions and risks

- **Who holds the Brain release slot is unknown.** No Oracle session was open on 916-alien at about 4:05 PM EST, but other sessions' pull requests were open. Step 1 settles it. The drain switch refuses a second owner, so never force it unless the owner is confirmed dead.
- **Conflicts with the security and repair work** are the largest risk. That work should merge first where the files overlap.
- **Order decision, December 24, 2026:** the order follows file overlap, not only impact. #2101 goes first among the overlapping ones because it changes what happens today when an AI provider fails. #2110 goes before the two big splits so dead code is not moved.
- **Low effort on the hardest issues.** Albert chose low effort. #2102, #2103 and #2104 need the most judgement. If one of those sessions fails its own gate twice, split the step smaller; do not raise the effort without Albert's word.
