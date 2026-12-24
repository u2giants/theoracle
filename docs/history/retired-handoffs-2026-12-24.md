---
summary: "Lessons, dead ends and decisions kept from 27 handoffs (2026-10-16 to 2026-11-19) retired 2026-12-24, with where each open item went."
kind: archive
status: done
read-when: "meeting a tooling, test or provider problem an older session may have solved, or tracing what became of a November 2026 handoff"
---

# Retired handoffs, 2026-12-24

27 handoffs older than 30 days were checked against `main` and retired under [`AGENTS.md`](../../AGENTS.md) §3a ([#535](https://github.com/u2giants/theoracle/issues/535)). For each one: its finished work is on `main`, its open items are carried below, and the lessons found nowhere else are kept here. Full originals: `git log --diff-filter=D -- HANDOFF.d/`.

Everything here is as of its original date. Check the code before relying on it.

## Where the open items went

| Item | Now carried by |
|---|---|
| Interview bot: staff sittings, live referral proof, restoring normal settings, two mis-filed answers | [plan_interview_conversation_rebuild.md](../../plan_interview_conversation_rebuild.md) row 11, [plan_interview_agent.md](../../plan_interview_agent.md) row 6, [#604](https://github.com/u2giants/theoracle/issues/604), [#518](https://github.com/u2giants/theoracle/issues/518) |
| Department review of the Company Map | [plan_oracle_company_map.md](../../plan_oracle_company_map.md) row 14, [#597](https://github.com/u2giants/theoracle/issues/597) |
| Repair steps D4 onward; C4 before/after context measurement | [plan_oracle_repair_and_consultant_upgrade.md](../../plan_oracle_repair_and_consultant_upgrade.md) STATUS and drift log |
| Chinese live proof and the China-office reader's pass | [plan_chinese_integration.md](../../plan_chinese_integration.md) rows 2.1, 2.2, 3.1, 4.2 |
| Meeting triage | [plan_meeting_triage_pipeline.md](../../plan_meeting_triage_pipeline.md) STATUS, [#593](https://github.com/u2giants/theoracle/issues/593) |
| Recommendation, bulk-import and admin-preview defects | [#2015](https://github.com/u2giants/theoracle/issues/2015) |
| Test transcripts, backup table, Trigger.dev connector, old branch, DNS record, embedding id | [#2016](https://github.com/u2giants/theoracle/issues/2016) |

## Superseded advice: do not follow it in the originals

- "Use the session pooler" for scripts. Production scripts never use port 5432 ([§12](../agents/12-credentials-and-environment.md)).
- "Never redeploy while jobs are queued." The drain procedure in [deployment.md](../deployment.md) replaced it.
- "A deploy does not apply `cmap` migrations." The brain applies them at start-up.
- "An unknown `effective_date` stays NULL." Intake now sets the upload date.
- Getting the Supabase service key from Vercel. Vercel returns encrypted text or `[SENSITIVE]`.

## Decisions

- **Questions and the brain (Albert, 2026-11-11, #518):** "we shouldn't be checking questions against previous questions. if it was answered, the data (answer) should be in the brain and it shouldn't have that question at all."
- **Non-English questions (Albert, 2026-11-13):** "we are an american company with no russian speakers… fix it at the source". Questions are written in English; translation for the China team happens when sending.
- **Model seats (Albert, November 2026):** "prepopulate the site with the model that won for each". The page it governed is gone.
- **Interview bot switch:** turning it off is always allowed; turning it on needs the owner.
- **405 entities without evidence (2026-11-05, #255):** kept on the map, folded into communities, no count backfill. Albert: "i don't know what the 405 evidence-less entities are, so i can't comment". Their mention and source counts stay wrong by design; a backfill needs a new owner decision.
- **Old text in public git history (#255):** the residual exposure was accepted; nothing was rotated.
- **Two people are excluded as licensing question targets.** Names are in the 2026-11-15T1332Z original, not here.

## Lessons: application

- **Interview sends:** `cmap.interview_send` is written only by the hourly tick. A direct proactive send records nothing and uses no quota. The cap counts a rolling 7 days.
- **Stopping sends (2026-11-10):** switching the bot off did not stop a tick already running; pausing every employee did. #510 now re-reads the switch before each send. Another session once switched it back on, so check the switch before trusting it.
- **Question backlog (about 8,400):** every area rebuild reworded its questions and never retired the old ones.
- **Interview proof:** to force a sitting, insert an `interview_tick` job on lane `main`. Nothing sends 8 PM to 8 AM or at weekends. Prove routing with a read-only dry run that does exactly what the tick does.
- **Evaluation score:** the mean measures how complete answers are (points plus sources). 0.4892 meant "halfway to complete", not "half the conclusions are wrong". Near-zero scores included honest "I don't know" answers.
- **Evaluation records:** the authoritative model list of a run is `models.stages.*` inside `cmap.eval_run.models`, not the top-level `vision` or `frontier` keys.
- **Invalid stored runs:** `eval_run` `db0d8e9d-d23e-4532-a19c-f754fe98b2dc` (0.0667) and `bea242ad-8258-44d4-9331-0512a4fec776` (0.0) ran on an empty graph because the runner skipped `run_resolve()` before `run_project()`. An evaluation on 0 entities is invalid.
- **Seed questions:** both real-corpus finalists scored 0 on the five seed questions, which describe the test fixtures. They cannot rank real-corpus runs.
- **Real-corpus diagram gate (2026-11-04):** 75 arrows, 62 labels, 0 invented, 67 of 67 reference arrows (Sonnet 5.5); Haiku read 79, 62, 0 and 65 of 67.
- **Never hand-write passages or mentions for a source.** It skips embeddings and breaks the next re-read. Go through `read_source`.
- **Recall meeting capture** posts only text and title, so those meetings are dated by upload time until it also passes `effective_date`.
- **`flow_step` and `process_flow` have no `updated_at`;** compare a content hash instead.
- **`office_location` was empty for all 59 directory rows,** so `employees.locale = 'zh-CN'` was the only China-office signal.
- **Extracted entity text can span PDF line breaks.** Probe the exact passage text before writing a fixture expectation.
- **Chatter filter (2026-10-28):** 66 passages were labelled chatter but only 15 skipped extraction, because skipping needs a score of at least 0.8.
- **GLM flat extraction** returned invalid JSON on 4 to 5 passages per pass in production, although the bake-off saw none. A plain re-queue succeeded.
- **Community reports were the cost centre:** 1 to 2 minutes each, about 4 hours for 230 in series. The first real-corpus run spent about $18, mostly on them.
- **Haiku 5.5** spent 777 to 1,424 reasoning tokens per answer before any content.
- **`40_employee_identities_data.sql` contains a `DELETE FROM employees`.** It is harmless only because the runner skips it while `employees.auth_user_id` is absent. Re-adding that column would run it again.
- **The tenant-wide Teams install route was removed in #402.** To reinstall for everyone, restore it from #384 or install per user through Graph with the app's own credential.

## Lessons: tests

- The test suite and a live smoke must never share a database: the clean-up truncates `cmap.*`. It also empties `cmap.function` by cascade, so seed functions in each test. `cmap.community` has no foreign key, so it must be truncated by name.
- Resume a long smoke; never truncate finished stages to "start clean". One restart lost 170 of 230 reports.
- The five map fixtures are frozen because later steps quote their contents. After any edit, re-run every step's tests. If a plan's done-when clashes with a fixture, record it in the pull request; do not edit the fixture.
- `map_seed` keys such as `licensing_community_id` are used by the browser suite; renaming one breaks it.
- `fake_embeddings` makes all vectors parallel, so similarity means nothing in those tests.
- `tests/fixtures/recorded/` is written by hand to match the fixtures; it is not live model output, and no `RECORD=1` tool exists.
- Give each parallel session its own FalkorDB container. A shared one dropped connections.
- Brain tests replace `resolve._post_chat(messages, settings)`, so the stage seat travels in a settings copy, not a new argument.
- Measure fixture counts with a probe before writing assertions.
- After resolving merge conflicts, run the full suite, not only the step's tests. Read every check yourself: a red advisory check does not block a merge.
- The map browser harness (`fake-supabase-auth.mjs`, `map_seed.py`, `playwright.map.config.ts`) can screenshot any signed-in admin page without production credentials, once the database has the `packages/db` migrations and an `auth.uid()` stub.
- `scripts/test-task-gates.sh` hung in local Git Bash on edge-dev; the CI run (about 30 seconds) is the authority.

## Lessons: code and libraries

- `isinstance(upload, fastapi.UploadFile)` is silently false; import `UploadFile` from `starlette.datastructures`.
- psycopg 3 runs a whole SQL file in one `execute` only without parameters. With parameters it fails with "cannot insert multiple commands into a prepared statement". No SQL splitter is needed.
- Streamed multipart uploads fail to parse here (httpx 0.28, starlette 1.10, python-multipart 0.0.32). Send real files or bytes.
- Ruff B008 rejects `Depends(...)` defaults; use `Annotated[User, Depends(...)]`.
- `zip(a, a[1:], strict=True)` always fails; loop over index pairs.
- FalkorDB 4.20.7: `GRAPH.DELETE` on a missing graph errors, so list graphs first; map-valued properties are rejected, so store JSON text; `shortestPath` works only in `WITH` or `RETURN`; a single-hop variable-length relationship binds as one edge, not a list.
- A hosted worker that dies with "Illegal instruction" has a library built for another processor. For hnswlib, build with `HNSWLIB_NO_NATIVE=1` (#27).
- The Supabase connector launcher uses `@latest`. If it misbehaves, pin it; 0.15.0 worked on 2026-11-04.

## Lessons: providers and access

- **Muse on OpenRouter was blocked from 2026-11-04** with a Meta-level 403 `user_blocked`, after bake-off bursts of about 15,000 to 17,000 requests a day (cause inferred). All 27 relations jobs failed, and the map had no relations because the re-read had already deleted the old ones. The direct Meta key kept working. Investigate with `GET /api/v1/activity`, not `/api/v1/generation`.
- A MiMoCode subscription key is not a hosted model key: it is loopback-only, ends with its process, and has no embeddings or `response_format`.
- Coolify API: send a `User-Agent` (Python's default gets Cloudflare 1010). Create a variable with POST; PATCH on a missing key returns 404.
- The Supabase service key was fetched through the management API (`/v1/projects/<ref>/api-keys?reveal=true`) with the CLI access token.
- `vercel env pull` writes `[SENSITIVE]` for sensitive values. Protected old deployments return 401 without the `x-vercel-protection-bypass` header.
- "Teams-enabled" means Graph `assignedPlans` has `service` `TeamspaceAPI` with `capabilityStatus` `Enabled`. Only the web app's own token can read installed apps; the mailbox app is scoped to one mailbox and cannot list users.
- Our GitHub token lacks `read:packages`, so listing images returns 403. A successful image workflow on the exact commit is the publish proof. Packages can be deleted from the owner's signed-in browser.
- `op item duplicate` does not exist. Copy a secret by piping an item template into `op item create`, never as an argument.
- For jobs longer than `op_run` allows, use `op run --env-file <file> -- <command>`.
- A client left "idle in transaction" for 34 minutes blocked other reads. Find it in `pg_stat_activity` and end it with `pg_terminate_backend`.

## Lessons: Windows and session tooling

- Windows arguments lose Chinese text and truncate long prompts. Pass a UTF-8 file: `--data-binary @file`, `git commit -F`, `--body-file`, or stdin. Set `PYTHONIOENCODING=utf-8` for scripts that print arrows.
- Git Bash time zones were wrong on some machines (`TZ=America/New_York` printed GMT). Compute New York time in PowerShell when the two disagree.
- Bare `bash` can start WSL with no system installed; use Git's `bash.exe`. PowerShell cannot run extensionless scripts in a pipeline.
- PowerShell expands `$PATH` and `${{` inside double-quoted here-strings: one bake-off chain "finished" in seconds with nothing run. Use single-quoted here-strings. It also reads `$env:ProgramFiles\Git` as one variable name and mangles `$env:VAR=...` one-liners; use a script file with `-ExecutionPolicy Bypass`.
- Write probe scripts to files; quoting breaks inline `python -c`. For a remote script, copy it over and send the secret on stdin. If Python there refuses `pip install`, use `--target <folder>`.
- If Windows OpenSSH fails with exit 255 inside tools, use Git's `ssh.exe`.
- `ai-pr-wait` needs `--repo u2giants/theoracle` when it cannot tell the repository. If it reports success yet times out, read `gh pr view --json mergeStateStatus`.
- `ai-task-gates check --before review` misjudges a clean checkout; run it where the branch's changes are. For class production, it accepts `--acknowledge "<Albert's exact words>"`.
- `ai-doc-safety` recognises dependency versions that look like private IPs only when Python is on the Bash path; do not quote one in prose.
- `claude -p --resume` cannot resume a session created with `--no-session-persistence`.
- GitHub's confirm box ignores automation that sets its value; focus it and send keystrokes.
- Fetch before judging another session's state; a stale `origin/main` once hid a merged pull request.
- Parallel pull requests conflict on plan STATUS rows. Rebase just before merging and keep both rows.
- A helper is stuck when 30 minutes pass with no commit, no process, no database change and no turn. Check the database counts first, and find the process by its command line, not a remembered number.
- Brief each child session to use a background waiter, keep it to its scope, and put owner questions the same day.
- Older GitHub posts signed `ah-desktop` came from the machine named `EDGE-DEV`.
