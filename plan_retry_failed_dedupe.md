# Plan: stop "Retry failed jobs" from piling up copies of company-wide jobs

Handoff: [HANDOFF.d/2026-12-02T1600Z-edge-dev3-claude-retry-failed-dedupe-plan.md](HANDOFF.d/2026-12-02T1600Z-edge-dev3-claude-retry-failed-dedupe-plan.md)
Issue: follow-up to u2giants/theoracle#801 (record progress there).

## STATUS (read first)

| Step | State | Evidence |
|---|---|---|
| 1. Change `retry_failed_jobs` | ✅ done (2026-12-02) | route groups failed rows by (kind, payload), requeues newest only, marks rest `superseded…` |
| 2. Tests | ✅ done (2026-12-02) | new `tests/test_retry_failed_dedupe.py` (7 cases) + `test_api_auth.py`: 32 passed locally |
| 3. Web button message | ✅ no change needed | `postAction` only logs "<label>: queued", never prints the response |
| 4. PR, CI, merge | ⬜ open | — |
| 5. Release and live proof | ⬜ open | — |

A fresh session starts at Step 4.

---

## Part 1 — Why

### 1. The goal

An admin clicks **Retry failed jobs** after an outage to restart work that failed. Today the button puts back every failed job, including dozens of old copies of the same company-wide job. Each copy redoes the whole company. Those copies take turns on the single main work lane and hold up real work (on 2026-12-02 they held up 4,255 source reads).

When this is done: one click puts back **at most one** copy of each company-wide job, never a copy when one is already waiting or running, and still puts back every per-source job. Old duplicate failures are marked as replaced, so the next click does not bring them back.

**If a step conflicts with this goal, the goal wins. Stop and flag it on #801.**

### 2. What this application is

The Oracle is POP Creations' "company brain". Repo `u2giants/theoracle`, default branch `main`.
- `apps/brain` — Python service (FastAPI + worker threads). Live at `https://oracle-brain.designflow.app`, deployed by Coolify (app `oracle-brain`, uuid `uge6pfm4qapktivto4981mtg`).
- `apps/web` — Next.js admin and chat site on Vercel, `https://oracle.designflow.app`. It forwards `/api/brain/*` to the brain.
- Database: Supabase Postgres, schema `cmap`. Jobs live in table `cmap.job`: `kind`, `payload` (jsonb), `state` (`queued` / `running` / `failed` / `done`), `attempts`, `error`, `lane`, `run_after`, `created_at`, `started_at`, `finished_at`.
- Each lane has one worker. It takes the **oldest** queued job of its lane (`apps/brain/brain/worker.py`, `claim` around line 165: `ORDER BY created_at ... FOR UPDATE SKIP LOCKED LIMIT 1`). So a pile of old jobs runs before newer ones.

### 3. What triggered this

On 2026-12-02 (issue #801), a model-provider outage made jobs fail for weeks. After the fix, `POST /jobs/retry-failed` was called once at about 9:10 AM EST. It requeued 4,387 jobs. Among them: 41 `process_pass`, 38 `evaluate` and 37 `communities` copies, all whole-company jobs, the oldest from 2026-11-12. They sat ahead of 4,255 `read_source` jobs. A session cancelled 36 + 40 + 37 extra copies by hand (marked `failed` with error `superseded: duplicate ... #801 recovery`).

How to reproduce, locally: put several failed `evaluate` rows with payload `{}` in `cmap.job`, call the route, and see they all go back to `queued`.

### 4. Scope

In:
- `retry_failed_jobs` in `apps/brain/brain/api/sources.py` (line ~839).
- Its tests in `apps/brain/tests/test_api_auth.py` (`test_reread_actions_queue_once`), plus a new test file.
- Small message change in `apps/web/app/map/sources/_components/sources-client.tsx` (button at line ~451) only if the response shape changes.

NOT in this plan:
- Any guard at insert time (`brain/db.py` `enqueue_job`) or claim time (`brain/worker.py`), or a unique index. Rejected, see §7.
- Changing `brain/chain.py` self-heal. It already avoids duplicates.
- Lane priorities or job ordering.
- Cleaning up existing production rows (already done by hand on 2026-12-02).

---

## Part 2 — What we already know

### 5. Current state of the code

`apps/brain/brain/api/sources.py:838-853`, as of `main` at b0a2666c:

```python
@router.post("/jobs/retry-failed")
def retry_failed_jobs(user: Annotated[User, Depends(require_admin)]) -> dict[str, Any]:
    """Put every failed job back on the queue with its retries restored."""
    ...
        rows = conn.execute(
            "UPDATE cmap.job SET state = 'queued', attempts = 0, run_after = now(), "
            "started_at = NULL, finished_at = NULL WHERE state = 'failed' RETURNING kind"
        ).fetchall()
    ...
    return {"requeued": len(rows), "by_kind": kinds}
```

Nothing is half-done. No branch exists for this work.

### 6. Key findings

- The duplicates came from the **route**, not from self-heal. `brain/chain.py` `_heal_graph` (around lines 186-216) queues a kind only when it is not active (`_active`, line 71) and not recently failed (`_recently_failed`, line 62). Codex (independent review, 2026-12-02) confirmed this.
- The route edits existing rows directly. It never goes through `enqueue_job` (`brain/db.py:116`) or `_queue` (`brain/chain.py:56`). So the fix has to live in the route.
- "Whole-company" versus "one item" is decided by the payload, not by the kind:
  - `process_pass`: `payload.source_id` set → one source; missing → whole sweep (`brain/process_pass.py:1198-1202`).
  - `contradictions`: same rule (`brain/contradictions.py:697-700`).
  - `read_source`: always has `source_id`.
  - `evaluate`, `communities`, `project`, `function_assign`, `resolve`, `meeting_sweep`, `ensure_chain`, `directory_sync`: payload is usually `{}` (whole company).
- `communities` adds a copy of itself on purpose, `{"continuation": true}`, while it runs (`brain/graph/communities.py:3013-3016`). Any rule that forbids two copies at once would break that.
- Existing test `test_reread_actions_queue_once` (`tests/test_api_auth.py:28`) expects `{"requeued": 2, "by_kind": {"read_source": 2}}` for two failed `read_source` jobs. That must still pass.

### 7. Rejected approaches

- **Unique index or insert-time guard** on "one queued/running per kind". Rejected: it would block the `communities` continuation (§6), and it does not touch the route's direct `UPDATE`. Codex agreed (2026-12-02).
- **Claim-time skip of duplicates** in `worker.py`. Rejected: touches every job, larger risk, and does not stop the pile from forming.
- **Hard-coded list of whole-company kinds.** Rejected: the list drifts when new kinds are added. Use the payload rule instead (§8).
- **Deleting old failed rows.** Rejected: failed rows are history the health page shows; mark them instead.

### 8. Decisions

Locked (2026-12-02, owner asked for this fix after a Codex check):
- Fix lives in the route only.
- A job is "the same work" as another when **kind and payload are equal** (jsonb `=`). Per-source jobs differ by `source_id`, so each one still comes back. Whole-company jobs with `{}` collapse to one. This needs no kind list.
- For each (kind, payload) group of failed rows: requeue only the **newest** one, and only if no row with the same kind and payload is already `queued` or `running`.
- The other failed rows in the group stay `failed`, with `error` set to `superseded by retry of <kept id>` (or `superseded: already queued or running`), and `finished_at` unchanged. A later click must not bring them back: rows whose error starts with `superseded` are skipped.
- Response keeps `requeued` and `by_kind`, and adds `superseded` (count).

Open (implementer's judgment):
- Single SQL statement versus a short Python loop. Pick whatever is clearest; it must run in one transaction.

---

## Part 3 — How to build it

### 9. Steps

**Step 1 — Change `retry_failed_jobs`** (`lead-only`: it decides what production work runs.)
- In `apps/brain/brain/api/sources.py`, inside one transaction:
  1. Pick failed rows that are not already superseded: `state = 'failed' AND (error IS NULL OR error NOT LIKE 'superseded%')`.
  2. Group by `(kind, payload)`. Per group, the "keeper" is the row with the newest `created_at` (break ties by `id`).
  3. If a row with the same `kind` and `payload` is `queued` or `running`, there is no keeper. Mark every row in that group `superseded: already queued or running`.
  4. Otherwise requeue only the keeper, using today's columns: `state='queued', attempts=0, run_after=now(), started_at=NULL, finished_at=NULL`. Mark the rest `superseded by retry of <keeper id>`.
  5. Return `{"requeued": n, "by_kind": {...}, "superseded": m}`.
- Update the docstring to say this.
- Gate: Step 2 tests pass.

**Step 2 — Tests** (`helper-ok`: the files and cases are fixed below. Stop and ask if an existing test other than `test_reread_actions_queue_once` fails, or if a case seems to need a rule change.)
- Keep `tests/test_api_auth.py::test_reread_actions_queue_once` passing unchanged, except it may also assert `"superseded": 0`.
- New file `apps/brain/tests/test_retry_failed_dedupe.py`, using the same `db`, `client`, `admin_headers` fixtures:
  - `test_whole_company_duplicates_requeue_once`: 5 failed `evaluate` `{}` → requeued 1 (the newest), superseded 4.
  - `test_per_source_jobs_all_requeue`: 3 failed `read_source` with different `source_id` → requeued 3.
  - `test_mixed_scope_process_pass`: 3 failed `process_pass {}` plus 2 with different `source_id` → requeued 3 (1 whole + 2 per source).
  - `test_skip_when_already_queued`: 2 failed `communities {}` plus 1 queued `communities {}` → requeued 0, superseded 2.
  - `test_second_click_does_not_replay`: after the first call, mark the kept job `done`, call again → requeued 0.
  - `test_continuation_payload_is_separate`: failed `communities {}` and failed `communities {"continuation": true}` → requeued 2.
- Gate: `cd apps/brain && DATABASE_URL=postgresql://oracle:oracle@localhost:<port>/brain_test FALKORDB_URL=redis://localhost:<port> uv run pytest -q tests/test_api_auth.py tests/test_retry_failed_dedupe.py` passes, and `uv run ruff check .` is clean. A local database needs Docker: `docker run -d --name rf-pg -e POSTGRES_USER=oracle -e POSTGRES_PASSWORD=oracle -e POSTGRES_DB=brain_test -p 55900:5432 pgvector/pgvector:pg16` and `docker run -d --name rf-fk -p 56900:6379 falkordb/falkordb:v4.20.7`.

**Step 3 — Web button message** (`helper-ok`. Stop and ask if the client code does more than show a message.)
- In `sources-client.tsx` near line 227, if the success message prints the response, add "N duplicates skipped" when `superseded > 0`. If it does not print the response, change nothing.
- Gate: `pnpm --filter @oracle/web build` passes.

**Step 4 — PR, CI, merge** (`lead-only`: merge decision.)
- Branch from `origin/main` in your own worktree, commit only the touched files, open a PR that references #801. Queue it with `ai-gh pr merge <pr> --repo u2giants/theoracle --auto --squash`, then wait with `ai-pr-wait <pr> --fit-tool-call`.
- Gate: PR merged; the `brain image` workflow for the merge commit succeeds.

**Step 5 — Release and live proof** (`lead-only`: production.)
- Follow `docs/deployment.md` "Brain service": drain, wait for `running == 0` (never switch while a job is running), pin `BRAIN_IMAGE_TAG` to the full merge SHA, deploy, check `/health` and `/worker/drain`, undrain. Write a "releasing / DONE" line in the shared release notes file if a coordinator names one.
- Live proof without making work: count failed rows grouped by `(kind, payload)` (read-only SQL). If any group has 2 or more, click **Retry failed jobs** once as an admin and check that each such group gave back at most one queued row. If no group has duplicates, record that and rely on the tests.
- Gate: a comment on #801 with the counts before and after.

No step waits more than 30 minutes.

### 10. Tests

Listed in Step 2. Full suite before the PR: `uv run pytest -q` in `apps/brain` with the local database (about 10 minutes; run it in the background).

### 11. Rules and traps

- Never push to `main`; branch and PR. Merge your own PR once CI is green.
- No shared-database structure change is needed. If you think one is, stop: it would start in `popcre/shared-db`.
- Do not delete job rows.
- Do not change `chain.py`, `worker.py` or `db.py`.
- jsonb `=` compares by value, so key order does not matter. Do not compare payloads as text.
- Sign every GitHub comment with `$AI_GH_SIGNATURE`. Quote times in EST.
- Never release while a job is `running` (this was broken once on 2026-12-02).

### 12. Access

- `gh` is signed in. `ai-gh`, `ai-pr-wait` are in `~/.local/bin`.
- 1Password vault `vibe_coding`: "Coolify API token - Oracle deploy - release sessions only (theoracle)" (Coolify API `http://100.66.37.58:8000/api/v1`), "Oracle Brain shared token - The Oracle (BRAIN_SHARED_TOKEN)" (field `BRAIN_SHARED_TOKEN`, sent as header `x-brain-token`). Admin calls also need header `x-user-id` = the `auth_user_id` of an active admin from `public.employee_identities` joined to `public.employees`.
- Supabase MCP `supabase-oracle` is read-only for queries.
- Use the 1Password `op_run` tool to pass secrets as environment variables; never print them.

---

## Part 4 — Landing it

### 13. Done means

- [ ] Route changed, tests from Step 2 added and green, full suite green.
- [ ] PR merged, brain image built for the merge SHA.
- [ ] Released through the drain process; `/health` ok; the deployed `BRAIN_IMAGE_TAG` equals the merge SHA.
- [ ] Live proof posted on #801.
- [ ] STATUS table updated with evidence; this plan and its handoff file deleted when all is done.

Risks:
- A payload that differs only by a harmless field (for example a timestamp) would not collapse. Acceptable: it errs toward retrying. Note any such kind on #801.
- Rollback: pin `BRAIN_IMAGE_TAG` back to the previous SHA and redeploy.

---

## Self-audit (2026-12-02)

1. Could a fresh session do this without asking? Yes. §2 explains the app and job table. §5 quotes the current code. §8 states the exact rule. §9 gives files, cases and commands, and §12 gives access.
2. Does it carry all the background, including what was ruled out? Yes: the incident and its counts are in §3, the evidence in §6, and the three rejected approaches with reasons in §7.
3. Could the implementer make a good call if a step is wrong? Yes. §1 states the goal and that it wins, and §8 separates locked from open decisions.

## Lead launch prompt

```
You are the lead for plan_retry_failed_dedupe.md in u2giants/theoracle. Read AGENTS.md, then the plan's STATUS table and all 13 sections. Work in your own git worktree from origin/main.
Do Steps 1, 4 and 5 yourself. Give Steps 2 and 3 to your helper after Step 1 is written.
Your helper is your own tool's smaller model — Haiku (high effort) for Claude Opus, Luna (high) for Sol, GLM Flash for GLM MAX, Mimo Flash for Mimo Pro. Never a full-strength model. Rules: https://github.com/popcre/ai-devops/blob/main/templates/system/model-tier-delegation.md
Helper rules: return finished work or an evidenced blocker; make no design decisions; no merges, pushes or GitHub posts; bring back anything matching a step's stop-and-ask trigger; if stuck 30 minutes, the lead takes the step back.
You check yourself: the helper's diff, the test run output, CI, the release, and the live proof. Update the STATUS table with evidence as each step finishes. Record results on #801.
```
