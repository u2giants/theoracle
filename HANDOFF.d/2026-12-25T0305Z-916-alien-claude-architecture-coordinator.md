---
summary: "Seven architecture fixes are planned as issues 2263 to 2269 and none is started. A coordinator runs one nested session per issue, in the order given here."
kind: handoff
status: OPEN
read-when: "Coordinating or doing any of the architecture fixes in issues 2263 to 2269."
issue: 2270
owner: claude/architecture-coordinator-handoff
---

# Architecture fixes: coordinate one nested session per issue (#2263 to #2269)

Written December 24, 2026, about 10:05 PM EST, on 916-alien. The `issue:` above is [#2270](https://github.com/u2giants/theoracle/issues/2270), which holds the review itself and the order of work. This file is finished only when all seven fixes are closed with proof.

## 0. Business decisions only the owner can make

None. Nothing in this workstream needs the owner before it starts.

**Already settled, do not re-ask:**
- Albert asked for this on December 24, 2026, in these words: "give me a prompt for a new session to act as coordinator and have nested subsessions fix each". That authorizes starting the nested sessions and doing the seven fixes.
- Oracle may be taken down for a release at any time (Albert, December 22, 2026: "Oracle is not a production system. You can take it down whenever you want."). Never lose data or queued jobs.
- Exhausted direct AI credit is normal. Never ask for a top-up.

## 1. What this application is

Oracle is the private Company Map of POP Creations, a licensed home-decor company. It reads company email, Teams chats, ClickUp, meetings and order systems, and answers staff questions with quoted evidence. Code: [u2giants/theoracle](https://github.com/u2giants/theoracle), a public repository.

- **Web app:** [apps/web](https://github.com/u2giants/theoracle/tree/main/apps/web), Next.js on Vercel, https://oracle.designflow.app. Vercel deploys every merge to `main`.
- **Brain service:** [apps/brain](https://github.com/u2giants/theoracle/tree/main/apps/brain), Python and FastAPI, on Coolify as `oracle-brain` ([health](https://oracle-brain.designflow.app/health)). A merge builds an image; putting it live is a separate release.
- **Database:** Supabase Postgres. Schema `cmap` belongs to Oracle alone. FalkorDB holds a copy of the map that can be rebuilt.

## 2. What we set out to do this session, and why

Albert asked for an architecture review and for a plan for each problem, filed as an issue. The review found a sound overall design and seven problems, all in how the brain is put together. The most urgent is about privacy: a recommendation stays readable by every signed-in employee after a document it was written from is withdrawn or restricted.

The next session coordinates the fixes. It starts one nested session per issue, keeps two sessions out of the same file, arranges releases, and checks the proof. It does no fix itself.

## 3. Current state

The review and seven plans are filed. **No fix is started: no branch, pull request, release or claim exists for any of them.** Each issue holds a complete 13-section plan with steps, tests, stop triggers and a launch prompt.

| Order | Issue | What it fixes | Main files | Start when |
|---|---|---|---|---|
| 1 | [#2263](https://github.com/u2giants/theoracle/issues/2263) | Recommendations keep text from withdrawn or restricted documents | `api/recommend.py`, `recommend/recommend.py`, `visibility.py`, `insights.py`, new SQL | now, first |
| 1 | [#2265](https://github.com/u2giants/theoracle/issues/2265) | The relationship graph is deleted before its replacement is ready | `graph/project.py`, `graph/query.py`, `_graph_context` in `answer/answer.py`, new SQL | step 1 now; steps 2 and 3 after [#2261](https://github.com/u2giants/theoracle/pull/2261) is merged or closed |
| 1 | [#2264](https://github.com/u2giants/theoracle/issues/2264), steps 1 to 4 | Answering and background reading share one process | `__main__.py`, `questions.py`, `config.py`, `main.py` | now |
| 1 | [#2269](https://github.com/u2giants/theoracle/issues/2269) | The web database toolkit remembers 94 old tables | `packages/db`, `pr-check.yml`, the quirks guide | now |
| 2 | [#2268](https://github.com/u2giants/theoracle/issues/2268), steps 1 to 3 | Nothing checks that website and brain agree on data | `api/decisions.py`, `apps/web`, `pr-check.yml` | #2269 merged |
| 2 | [#2264](https://github.com/u2giants/theoracle/issues/2264), steps 5 and 6 | Create the second service and switch over | Coolify, `docs/deployment.md` | its steps 1 to 4 live, and the release slot is ours |
| 3 | [#2266](https://github.com/u2giants/theoracle/issues/2266) | Job rules are spread over many lists | `worker.py`, `db.py`, `chain.py`, 38 callers | #2264 steps 1 to 4 merged, and #2101, #2108, #2280 and #2295 closed |
| 4 | [#2267](https://github.com/u2giants/theoracle/issues/2267) | 54 modules depend on each other in one loop | many files | #2266 and #2268 steps 1 to 3 merged, and #2102, #2103 and #2110 closed. Its step 1 (the advisory check) may merge earlier |
| 5 | [#2268](https://github.com/u2giants/theoracle/issues/2268), steps 4 and 5 | The remaining web areas | `apps/web`, `api/` | #2267 step 2 merged, and only if the first area proved worthwhile |

"Merged" unlocks the next issue. Live proof can follow in the same session while the next one starts.

**This session's own work:** eight issues are filed and were read back against their sources. This handoff is on `main` once you can read it there. No code changed. No test suite was run and no live data was checked.

## 4. What did not work

- **Treating a missing field name as a broken page.** The review first reported a mismatch on the decisions page. It was wrong: `api/decisions.py` takes those names from SQL aliases. A scan of 697 web fields found no real mismatch. Do not "fix" it.
- **Putting the new structure checks inside "brain tests".** That is the one check that blocks merges, and the owner allows only checks against data damage or leaked secrets to block. #2266 and #2267 were corrected to use an advisory job. The register test in #2263 may stay in "brain tests", because it prevents a privacy leak.
- **Assuming the recommendation table was untouched.** Another session's open [#2274](https://github.com/u2giants/theoracle/pull/2274) changes the same files. The #2263 plan was corrected to work whichever merges first.
- **Running brain tests on 916-alien.** It has no local Postgres. Use the automatic run on each pull request.
- **Starting all seven at once.** Ruled out: `worker.py`, `db.py`, `answer.py` and `api/` are each touched by several issues and by the maintainability work. The table in section 3 is the answer.

## 5. Root causes and key findings

Findings and line numbers were taken at commit [a7765d90](https://github.com/u2giants/theoracle/commit/a7765d90ec81f7fc33204c4413e12299db6e4e62). `main` moves quickly, so **find code by name, not by line number**.

- **#2263:** each table that holds text written from documents must be remembered by hand in the withdrawal code, and recommendations were forgotten. #2274 adds the list of source documents but does not hide the text and does not fill in old rows.
- **#2264:** two things stop a simple split. The "a question is in progress" signal lives in memory, and start-up cleaning of interrupted jobs assumes exactly one worker. Never run two workers.
- **#2265:** entity names and descriptions come straight from the graph with no fresh permission check; only relationships are re-checked. Keeping the old graph for longer must not keep withdrawn knowledge visible.
- **#2266:** many differences between job callers are deliberate. The plan lists them.
- **#2267:** the loops are hidden, because the imports that close them sit inside functions.

**Other work in progress (checked about 10:05 PM EST, December 24):**

| Work | Touches | Affects |
|---|---|---|
| Maintainability coordinator, chat "2. Code Quality & Maintainability FIX- Oracle" on 916-alien, issues #2101 to #2110, [its handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-24T2106Z-916-alien-claude-maintainability-coordinator.md) | `answer.py`, `seats.py`, `db.py`, `relations.py`, `communities.py`, `api/` | #2265, #2266, #2267 |
| [#2274](https://github.com/u2giants/theoracle/pull/2274), chat "Repair program: remaining steps (#520)" on edge-dev4 | the recommendation files, SQL 130 | #2263 |
| [#2273](https://github.com/u2giants/theoracle/pull/2273) | `docs/architecture.md`; records the rule #2263 applies | #2263 |
| [#2261](https://github.com/u2giants/theoracle/pull/2261) | `graph/project.py`, `resolve/resolve.py` | #2265 |
| [#2257](https://github.com/u2giants/theoracle/pull/2257) | `contradictions.py`, `api/map.py` | #2267 |
| [#2250](https://github.com/u2giants/theoracle/pull/2250), [#2251](https://github.com/u2giants/theoracle/pull/2251) | `extract/relations.py` | #2266 |
| [#2042](https://github.com/u2giants/theoracle/pull/2042) (draft, conflicts) | `__main__.py`, `worker.py` | #2264, #2266 |
| Performance review, chat "4. Performance & Efficiency Audit ORacle" on 916-alien, issues [#2278](https://github.com/u2giants/theoracle/issues/2278) to [#2307](https://github.com/u2giants/theoracle/issues/2307), filed 9:59 PM EST | see the next table | #2263 to #2266 |

**Performance issues that change the same code.** Found by searching those 30 plans for our file names. The order is a recommendation; agree it with whoever runs them.

| Performance issue | Same code as | Recommended order |
|---|---|---|
| [#2297](https://github.com/u2giants/theoracle/issues/2297), paying again for suggestions already judged | #2263, `run_recommend` | #2263 first, because it is about privacy |
| [#2291](https://github.com/u2giants/theoracle/issues/2291), department questions copy the whole department | #2265, `_graph_context` | one after the other, never together |
| [#2290](https://github.com/u2giants/theoracle/issues/2290), [#2296](https://github.com/u2giants/theoracle/issues/2296), [#2300](https://github.com/u2giants/theoracle/issues/2300) | #2265, `graph/project.py` | one after the other |
| [#2295](https://github.com/u2giants/theoracle/issues/2295), one worker for all decision jobs | #2264, worker start-up in `__main__.py` | #2295 first if already started, otherwise #2264 step 2 first |
| [#2280](https://github.com/u2giants/theoracle/issues/2280), workers sort the whole waiting list | #2266, `worker.py` and the "already queued" checks | #2280 and #2295 before #2266, which must keep whatever they change |

Check these lists again before starting each session. Do not edit, merge or close those pull requests.

## 6. Exact next steps

1. **Check the ground.** Read [AGENTS.md](https://github.com/u2giants/theoracle/blob/main/AGENTS.md), this file, [#2270](https://github.com/u2giants/theoracle/issues/2270), the seven issues, the open pull requests and the newest comments on [#768](https://github.com/u2giants/theoracle/issues/768). *You'll know it worked when* you can say who holds the Brain release slot, who is next, and which files other sessions have open.
2. **Tell the maintainability coordinator, and the performance coordinator if there is one,** which files you will touch and when. Agree on the performance order in section 5, and on two points: #2265 merges its small `answer.py` change before #2103 starts splitting that file, or after it finishes; and #2266 and #2267 wait as in section 3. *You'll know it worked when* each has answered. If a chat is closed, read its handoff and issue states and carry on. If #2280 or #2295 has no owner once everything else #2266 needs is done, start #2266 without it and say so on that issue.
3. **Start the four order-1 sessions,** #2263 first. One nested session per issue, each in its own worktree cut from current `main`, with the brief below. *You'll know it worked when* each start returned a session id and four are running.
4. **Start each later session as soon as its "Start when" is met.** Verify the merge on GitHub first. Do not wait for a whole group. Resume #2264 and #2268 in their original sessions. *You'll know it worked when* the new session is running and no two running sessions edit the same file.
5. **Arrange releases.** One Brain release at a time, following "Release steps" in [docs/deployment.md](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md). Ask for the slot on #768, where other sessions already queue. Release #2263 steps 1 to 3 as early as you can. Give #2264 step 5 a release of its own. *You'll know it worked when* health is good, the live version matches the released commit, and `GET /worker/drain` shows `"draining": false`.
6. **Check each result yourself.** Read the merged change and the proof on the issue. A session's own report is not proof. Close an issue only when every item in its "Definition of done" has evidence a reader can open, then tick it on #2270. *You'll know it worked when* the issue is closed with a link to that evidence.
7. **Finish.** When all seven are closed, close #2270, delete this file in the last change, and give Albert a short plain result. *You'll know it worked when* all eight issues show closed and this file is gone from `main`.

### Brief for each nested session

Give each session this text with the issue number filled in, plus its "Start when" note from section 3:

> You own GitHub issue #N in u2giants/theoracle, and only that issue. Read AGENTS.md, then the whole issue; it is your plan. Then read section 5 of the coordinator handoff for what changed since it was written. Line numbers are from commit a7765d90, so find code by name. Do the `lead-only` steps yourself. Give `helper-ok` steps to your own tool's smaller model (Claude Haiku, high effort), never a full-strength model, and check its work. Work in your own worktree, declare the task class with `ai-task-gates`, and open small pull requests. Merge your own once every check has finished and none failed. Never merge on red. Touch only the files your plan names; if you need another, ask the coordinator first. Ask the coordinator for the release slot before any drain or deploy. Never put secrets, employee names, real file names or company data in the public repository. Post proof on the issue, signed with `$AI_GH_SIGNATURE`. Report to the coordinator only when finished, blocked, or needing a decision or the release slot.

## 7. Constraints and gotchas in force

- The coordinator does no fix work, and never lets two running sessions edit the same file.
- Albert did not name a model for these sessions. Default: the coordinator's own model at `low` effort, as he chose for the maintainability fixes on the same day. A nested session cannot use a costlier model family or a higher effort than the session that starts it.
- Never push to `main`. Use a branch and a pull request. The AI merges; Albert does not.
- Only "brain tests" is a required check. The merge command will go past any other failure, so read every result first.
- Anything touching a `.sql` file or `packages/db` is class `shared-db` for `ai-task-gates` and needs an explicit `--base`. Schema `cmap` is Oracle's own, so the shared-database claim process does not apply. #2269 describes tables in the shared `public` schema: it must change no live table. Workflow files are class `deployment`.
- SQL numbers must be unique. Take the next free one from `main` **and** the open pull requests; 121, 122 and 130 are already used or claimed, and 100 to 109 are reserved.
- Production scripts never use the session pooler (port 5432). Read through the Supabase connection and write in transaction mode (port 6543).
- Exactly one background worker may ever run (#2264).
- Never run blocking loops over about two minutes; messages from the coordinator arrive only between tool calls. Nothing may hold work for more than 30 minutes.
- If a nested session stops before finishing, keep its branch and restart from its last pushed commit.

## 8. Access and environment

- GitHub: `gh` is signed in as `u2giants`. Sign posts with `$AI_GH_SIGNATURE`; if it is empty, run `ai-gh-signature`.
- Secrets are in the 1Password vault `vibe_coding`; never print a value. See [credentials and environment](https://github.com/u2giants/theoracle/blob/main/docs/agents/12-credentials-and-environment.md).
- In the closing session on 916-alien, the `supabase-oracle` connection failed to start. The general Supabase connector was available but was not tried. Check it before planning live database proof.
- #2263 step 6 and #2268 step 5 need someone signed in to https://oracle.designflow.app. Look for an existing sign-in in the browser first.
- On 916-alien, `TZ=America/New_York date` in Git Bash prints GMT. Use PowerShell time-zone conversion for EST.

## 9. Open questions and risks

- **How many recommendations are affected is unknown.** #2263 step 6 measures it. Some old ones will disappear because their sources cannot be proven. That is intended.
- **Whether two graphs fit in memory is unknown.** #2265 step 1 measures it before anything is built.
- **Coolify's present settings for the brain are unknown.** #2264 step 1 records them. Its section 13 has the fallback.
- **Two or three coordinators work in one repository.** This is the largest risk. Section 3 puts the overlapping issues last for that reason.
- **Order decision, December 24, 2026:** privacy first, then faults that people can meet, then structure. #2266 and #2267 come after the maintainability work and the queue fixes, because they touch most of the same files.
- **#2268 may stop after its first area.** Its plan says when. Stopping there with the reason recorded on the issue counts as finished.
