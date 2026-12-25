---
summary: "Eleven best-practice and idiomatic-pattern fixes are planned as issues 2651 to 2661 (overview 2662) and none is started. A coordinator runs one helper session per issue, in the wave order given here."
kind: handoff
status: OPEN
read-when: "Coordinating or implementing any of the idiomatic-patterns and best-practices fixes in issues 2651 to 2662."
issue: 2662
owner: antigravity/idiomatic-patterns-coordinator-handoff
---

# Idiomatic patterns & best-practices fixes: coordinate one helper session per issue (#2651 to #2661)

Written December 25, 2026, about 4:16 PM EST, on `edge-dev`. The `issue:` above is [#2662](https://github.com/u2giants/theoracle/issues/2662), which holds the overview, severity-ranked findings, recommended modern alternatives, and execution order. This file is finished only when all eleven fixes ([#2651](https://github.com/u2giants/theoracle/issues/2651) to [#2661](https://github.com/u2giants/theoracle/issues/2661)) and [#2662](https://github.com/u2giants/theoracle/issues/2662) are closed with live proof.

## 0. Business decisions only the owner can make

None — nothing in this workstream needs the owner before it starts.

**Already settled, do not re-ask:**
- On December 25, 2026, Albert authorized this coordinator workflow in his chat in these exact words: `"give me a prompt for a new session to act as coordinator and have individual helpers fix each"`. That authorizes launching one individual helper/nested session per issue and landing all eleven fixes ([#2651](https://github.com/u2giants/theoracle/issues/2651) to [#2661](https://github.com/u2giants/theoracle/issues/2661)).
- Oracle may be taken down for a release at any time (Albert, December 22, 2026: `"Oracle is not a production system. You can take it down whenever you want."`). Never lose data or queued jobs.
- Exhausted direct AI credit is normal (owner ruling, December 15, 2026); never ask for a top-up.
- The Teams interview bot stays off during verification ([#518](https://github.com/u2giants/theoracle/issues/518)) until accuracy work finishes.

## 1. What this application is

The Oracle is POP Creations' internal Company Map. It reads company emails, Teams chats, ClickUp tasks, meetings, documents, and order systems, and answers staff questions with quoted source evidence. Code lives in [u2giants/theoracle](https://github.com/u2giants/theoracle), a public repository.

- **Web app:** [apps/web](https://github.com/u2giants/theoracle/tree/main/apps/web), Next.js 16 + React 19 + TypeScript 5.9 + Zod v4 on Vercel (`https://oracle.designflow.app`). Vercel auto-deploys every merge to `main`.
- **Brain service:** [apps/brain](https://github.com/u2giants/theoracle/tree/main/apps/brain), Python 3.12 + FastAPI + Starlette + Pydantic v2 + psycopg3, running with its background workers on Coolify as `oracle-brain` ([health](https://oracle-brain.designflow.app/health)). A merge builds a GHCR image; putting it live is a separate release via `BRAIN_IMAGE_TAG`.
- **Packages:** [packages/auth](https://github.com/u2giants/theoracle/tree/main/packages/auth), [packages/db](https://github.com/u2giants/theoracle/tree/main/packages/db), and [packages/shared](https://github.com/u2giants/theoracle/tree/main/packages/shared).
- **Database:** Supabase Postgres. Schema `cmap` belongs to Oracle alone (`apps/brain/brain/sql/*.sql`); five `public` tables belong to `packages/db`. FalkorDB holds a rebuildable copy of the company map.

## 2. What we set out to do this session, and why

Albert asked on December 25, 2026 for a codebase review against current language and framework best practices and idiomatic patterns (anti-patterns, outdated/deprecated APIs, improper language features, missing modern patterns, configuration/environment handling, and logging/observability), ranked by severity with recommended modern alternatives, and for a full `implementation-plan-writer` fix plan per finding filed as a GitHub issue.

The audit completed at commit [70906371](https://github.com/u2giants/theoracle/commit/709063711ac52eb5bf75b01f3eff01c93b5381a4) across all 222 Python modules in `apps/brain/brain` and 156 owned TypeScript/TSX files in `apps/web` and `packages/*`, including **Modern Web Guidance** (`modern-web-guidance@1.0.3` legacy scan). Twelve issues are live and cross-linked.

The next session acts strictly as **coordinator**: launches one individual helper/nested session per issue in wave order, prevents file collisions across helpers and sibling coordinators, sequences Brain releases, independently verifies merged diffs and live proof, and closes each issue. It does no fix work itself.

## 3. Current state

All twelve issues are open on GitHub: overview [#2662](https://github.com/u2giants/theoracle/issues/2662) and eleven standalone, self-audited 13-section plans ([#2651](https://github.com/u2giants/theoracle/issues/2651) to [#2661](https://github.com/u2giants/theoracle/issues/2661)). **No fix is started: no code branch, pull request, or release exists for any of them.**

| Wave | Issue | Severity | What it fixes | Main files | Start when |
|---|---|---|---|---|---|
| 1 | [#2651](https://github.com/u2giants/theoracle/issues/2651) | High | Brain DB pools race on start-up, never close on shutdown, and 6 module globals mutate without locks | `db.py`, `__main__.py`, `main.py`, `graph_ms.py`, `collect.py`, `heartbeat.py`, `private_talk.py`, `worker.py` | now (check open [#2042](https://github.com/u2giants/theoracle/pull/2042) on `__main__.py`/`worker.py` and [#2604](https://github.com/u2giants/theoracle/pull/2604) on `test_intake_collect.py`) |
| 1 | [#2652](https://github.com/u2giants/theoracle/issues/2652) | High | Archived `botbuilder ^4.23.3` (EOS Dec 31, 2025) handles public Teams webhook JWT auth | `apps/web/package.json`, `lib/teams-bot-adapter.ts`, `api/teams/bot/messages/route.ts`, `api/teams/bot/proactive/route.ts` | now |
| 1 | [#2653](https://github.com/u2giants/theoracle/issues/2653) | High | Unbounded Office XML parsing (`defusedxml`), `pickle` cache, 17 runtime `assert` guards | `read/dates.py`, `read/office.py`, `resolve/parties.py`, `extract/structured.py`, `pyproject.toml`, `uv.lock` (+ remaining `assert` sites) | now (check open [#2635](https://github.com/u2giants/theoracle/pull/2635)/[#2636](https://github.com/u2giants/theoracle/pull/2636) on `decisions.py`/`relations.py` and [#2604](https://github.com/u2giants/theoracle/pull/2604) on `answer.py`) |
| 2 | [#2654](https://github.com/u2giants/theoracle/issues/2654) | Medium | `BaseHTTPMiddleware` privacy screen and 18 legacy FastAPI `Header`/`Query` defaults | `mail_privacy.py`, `api/deps.py`, `api/mcp.py`, `api/correction_notes.py`, `api/flags.py`, `api/map.py`, `docs/agents/11-intentional-quirks.md` | `#2653` merged (shares `pyproject.toml`), or rebase cleanly; MUST merge before `#2656` touches `mail_privacy.py` |
| 2 | [#2655](https://github.com/u2giants/theoracle/issues/2655) | Medium | 22 plain `str` secrets + 22 `os.environ` reads in Brain; lazy Zod v4 `lib/env.ts`, `timingSafeEqual`, `.env.example` | `brain/config.py`, 9 Brain modules, `apps/web/lib/env.ts`, `lib/brain-service.ts`, `lib/auth-guard.ts`, `.env.example`, `docs/configuration.md` | check [#2636](https://github.com/u2giants/theoracle/pull/2636) (`config.py`), [#2637](https://github.com/u2giants/theoracle/pull/2637) (`sizing.py`), and coordinate `impersonationSecret()` with [#2643](https://github.com/u2giants/theoracle/issues/2643) |
| 2 | [#2657](https://github.com/u2giants/theoracle/issues/2657) | Medium | Zero Next.js 16 error/not-found boundaries, `catch` over `redirect()`, unvalidated UUID, Zod v3 calls | `app/error.tsx`, `global-error.tsx`, `not-found.tsx`, `lib/auth-guard.ts`, `api/teams/live/start/route.ts`, `impersonate/start/route.ts`, `api/teams/bot/proactive/route.ts`, `admin/employees/_actions.ts` | `#2652` merged (`teams/bot/proactive/route.ts`); coordinate `auth-guard.ts` with [#2643](https://github.com/u2giants/theoracle/issues/2643) and [#2305](https://github.com/u2giants/theoracle/issues/2305) |
| 2 | [#2658](https://github.com/u2giants/theoracle/issues/2658) | Medium | `brainRequest` lacks `AbortSignal` (27 client fetchers, 3 unguarded), proxies drop `req.signal`, IME-unsafe Enter submit | `lib/brain-request.ts`, `app/map/_components/brain.ts`, `api/brain/[...path]/route.ts`, `api/mcp/[transport]/route.ts`, `mark-wrong.tsx`, 27 client components | Steps 1–3 now; coordinate Step 4 with [#2306](https://github.com/u2giants/theoracle/issues/2306) (`ask-client.tsx`, `sources-client.tsx`, `corrections-client.tsx`) and proxy route with [#2307](https://github.com/u2giants/theoracle/issues/2307) |
| 3 | [#2656](https://github.com/u2giants/theoracle/issues/2656) | Medium | Cross-service `x-request-id` correlation, JSON stdout logs, `G003`/`TRY400`, 10 silent API catches | `request_context.py`, `main.py`, `__main__.py`, `kept_log.py`, `mail_privacy.py`, `seats.py`, `worker.py`, `apps/web/lib/logger.ts`, `proxy.ts`, proxy/API routes | `#2654` (`mail_privacy.py`) and `#2651` (`__main__.py`, `main.py`) merged; coordinate proxy routes with `#2658` |
| 3 | [#2659](https://github.com/u2giants/theoracle/issues/2659) | Low | Zero `psycopg.sql` usage; dynamic identifiers/clauses built with f-strings | `api/entities.py`, `api/functions.py`, `api/constitution.py`, `api/correction_notes.py`, `api/flags.py`, `db.py` | `#2651` (`db.py`) and `#2654` (`api/flags.py`, `api/correction_notes.py`) merged; coordinate with [#2645](https://github.com/u2giants/theoracle/issues/2645) |
| 3 | [#2660](https://github.com/u2giants/theoracle/issues/2660) | Low | `urllib.request` → `httpx`, timezone-explicit dates (`America/New_York` / `UTC`), `shutil.which("tesseract")`, Ruff `DTZ`/`S310`/`S607` | `seats.py`, `provider_registry.py`, `item_candidates.py`, `late_samples.py`, `resolve/parties.py`, `resolve/understanding.py`, `read/picture_secrets.py`, `pyproject.toml` | [#2548](https://github.com/u2giants/theoracle/pull/2548) (`late_samples.py`), `#2653` (`parties.py`), and `#2656` (`seats.py`) merged; align with [#2303](https://github.com/u2giants/theoracle/issues/2303) |
| 3 | [#2661](https://github.com/u2giants/theoracle/issues/2661) | Low | 15 web unit tests excluded from `tsc`; `verbatimModuleSyntax` and `noUnused*` disabled | `apps/web/tsconfig.test.json`, `tsconfig.base.json`, `apps/web/package.json`, `.github/workflows/pr-check.yml` | last — after web PRs (`#2652`, `#2655`, `#2657`, `#2658`) merge so all new code is checked in one pass |

"Merged" unlocks the next wave. Live proof can follow right after each merge while the next non-overlapping helper starts.

**This session's own work:** pulled latest `origin/main` (from `793d2a74` to `70906371`, then synced to `520c3ed2` before writing this handoff), audited both stacks, published [#2651](https://github.com/u2giants/theoracle/issues/2651)–[#2662](https://github.com/u2giants/theoracle/issues/2662), and opened this handoff PR. No application code changed.

## 4. Everything we tried that did NOT work

- **Auditing the initial worktree commit (`793d2a74`):** It was 722 commits behind `origin/main` (`70906371`). Fast-forwarded cleanly before auditing. Every helper worktree MUST be cut from fresh `origin/main`.
- **Running web `typecheck`, `lint`, and dependency-using tests without installing packages:** The audit worktree lacked `node_modules`, so `tsc`, `eslint`, and tests importing `botbuilder` / `drizzle-orm` / `next` failed immediately. Each web helper must run `pnpm install --frozen-lockfile` in its own worktree first.
- **Wrong script interpreters on Windows:** `ai-housekeeping` and `ai-doc-safety` are bash scripts (calling them via Python raises `SyntaxError`); `ai-gh-signature` is a Python script (calling it via bash fails). Call each with its right runner (`bash` vs `python`).
- **Running all eleven fixes at once:** Ruled out because `mail_privacy.py`, `db.py`, `pyproject.toml`, `api/teams/bot/proactive/route.ts`, `api/brain/[...path]/route.ts`, `auth-guard.ts`, and `seats.py` overlap across our issues and sibling reviews. Use the wave table in Section 3.
- **`ai-housekeeping` GitHub issue lookup timed out at wrap-up:** 21 shared handoffs printed `UNKNOWN` instead of `OPEN`/`SUCCESSOR REVIEW`. Check issue state directly with `gh issue view` when reviewing handoffs.

## 5. Root causes and key findings

Audit line numbers were taken at commit [70906371](https://github.com/u2giants/theoracle/commit/709063711ac52eb5bf75b01f3eff01c93b5381a4). By wrap-up (~4:16 PM EST, Dec 25, 2026), `main` had already advanced to [520c3ed2](https://github.com/u2giants/theoracle/commit/520c3ed2), including [PR #2610](https://github.com/u2giants/theoracle/pull/2610) (`refactor(brain): remove code only tests used (#2110)`), which modified `config.py`, `worker.py`, `collect.py`, `sizing.py`, and `office.py`. **Always locate code by function/symbol name, never by line number.**

**Open pull requests touching overlapping files (checked Dec 25, 2026, ~4:15 PM EST):**

| Pull request | Touches | Affects |
|---|---|---|
| [#2636](https://github.com/u2giants/theoracle/pull/2636) | `config.py`, `decisions.py`, `relations.py`, `api/sources.py`, `embed.py` | `#2655`, `#2653` |
| [#2635](https://github.com/u2giants/theoracle/pull/2635) | `decisions.py`, `relations.py`, `llm.py`, `embed.py` | `#2653` |
| [#2637](https://github.com/u2giants/theoracle/pull/2637) | `intake/sizing.py`, `intake/clickup.py`, `intake/clickup_replies.py` | `#2655` |
| [#2604](https://github.com/u2giants/theoracle/pull/2604) | `answer/answer.py`, `test_intake_collect.py` | `#2653`, `#2651` |
| [#2548](https://github.com/u2giants/theoracle/pull/2548) | `late_samples.py`, `test_late_samples.py` | `#2660` |
| [#2042](https://github.com/u2giants/theoracle/pull/2042) (draft) | `__main__.py`, `worker.py`, `passage_index.py` | `#2651`, `#2656` |

(Also open but non-overlapping with our core files: [#2639](https://github.com/u2giants/theoracle/pull/2639), [#2638](https://github.com/u2giants/theoracle/pull/2638).)

**Other active review coordinators to check before starting Wave 2/3:**

| Coordinator / Workstream | Reference | Key overlaps |
|---|---|---|
| Maintainability (`#2101`–`#2110`) | [handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-24T2106Z-916-alien-claude-maintainability-coordinator.md) | `answer.py` (`#2103`), `pyproject.toml`/`mypy` (`#2107`), `relations.py` (`#2108`) |
| Architecture round 1 (`#2263`–`#2270`) | [handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-25T0305Z-916-alien-claude-architecture-coordinator.md) | `db.py`/`__main__.py`/`worker.py` (`#2264`, `#2266`), API contracts (`#2268`) |
| Architecture round 2 (`#2643`–`#2649`) | [handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-25T2110Z-edge-dev-antigravity-architecture-2026-12-25-coordinator.md) | `impersonationSecret()`/proxy (`#2643` → `#2655`, `#2657`), API SQL (`#2645` → `#2659`), DB pools (`#2647` → `#2651`) |
| Performance (`#2278`–`#2307`) | [#2303](https://github.com/u2giants/theoracle/issues/2303), [#2305](https://github.com/u2giants/theoracle/issues/2305), [#2306](https://github.com/u2giants/theoracle/issues/2306), [#2307](https://github.com/u2giants/theoracle/issues/2307) | `httpx` reuse (`#2303` → `#2660`), auth checks (`#2305` → `#2657`), client polling/redraws (`#2306` → `#2658`), proxy timeout (`#2307` → `#2658`) |
| Brain 7-day log retention | [#2601](https://github.com/u2giants/theoracle/issues/2601) | `kept_log.py` privacy filter MUST stay intact in `#2656` |

## 6. Exact next steps

1. **Check the ground.** Read [AGENTS.md](https://github.com/u2giants/theoracle/blob/main/AGENTS.md), this handoff, [#2662](https://github.com/u2giants/theoracle/issues/2662), the eleven plan issues, open pull requests, and the newest comments on [#768](https://github.com/u2giants/theoracle/issues/768). *You'll know it worked when* you can name who holds the Brain release slot and which open PRs overlap Wave 1.
2. **Coordinate with sibling coordinators.** Check the handoffs and issues in Section 5 before launching Wave 2/3 helpers that share `auth-guard.ts`, `config.py`, `api/brain/[...path]/route.ts`, `corrections-client.tsx`, or `api/*.py`. *You'll know it worked when* no active sibling session is editing the same file as a helper you are about to launch.
3. **Launch Wave 1 helpers (`#2651`, `#2652`, `#2653`).** Start one dedicated helper/nested session per issue, each in its own fresh worktree cut from current `origin/main`, using the brief template below. You may also launch `#2658` Steps 1–3 in parallel if no open PR touches `brain-request.ts`, `brain.ts`, `mark-wrong.tsx`, `constitution-client.tsx`, `review-client.tsx`, or `process-flows.tsx`. *You'll know it worked when* each launch returned a live session/subagent ID and zero running helpers overlap files.
4. **Launch Wave 2 (`#2654`, `#2655`, `#2657`, `#2658`) and Wave 3 (`#2656`, `#2659`, `#2660`, `#2661`) as each gate clears.** Verify each dependency PR shows `MERGED` on GitHub before starting the dependent helper. *You'll know it worked when* every wave starts without merge conflicts across helpers.
5. **Sequence Brain Coolify releases.** One Brain release at a time via [#768](https://github.com/u2giants/theoracle/issues/768) following "Release steps" in [docs/deployment.md](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md). Batch merged Brain fixes into one release when practical. Vercel auto-deploys web merges to `main`. *You'll know it worked when* `/health` reports `ok: true, db: true`, the live version matches the released commit SHA, and `GET /worker/drain` shows `"draining": false`.
6. **Independently verify and close each issue.** Read each merged diff, CI status (including advisory checks), deployed SHA, and live proof on the issue — never accept a helper's self-report alone. Close each issue only when every Definition of Done checkbox has concrete artifact evidence, then tick it on [#2662](https://github.com/u2giants/theoracle/issues/2662). *You'll know it worked when* the issue is closed with links to its PR, CI run, and live proof.
7. **Finish.** Once all eleven issues are closed with live proof, close [#2662](https://github.com/u2giants/theoracle/issues/2662), delete this handoff file in the final PR, and send Albert a short plain-English summary. *You'll know it worked when* all twelve issues show closed and this file is removed from `main`.

### Brief template for each individual helper session

Give each helper this brief with `#N` and its Section 3 "Start when" note filled in:

> You own GitHub issue `#N` in `u2giants/theoracle`, and ONLY that issue. Read `AGENTS.md`, then the entire issue `#N` (it is your complete 13-section plan, including its Lead launch prompt and stop-and-ask triggers). Also check Section 5 of the coordinator handoff `HANDOFF.d/2026-12-25T2116Z-edge-dev-antigravity-idiomatic-patterns-coordinator.md` for overlapping work. Audit line numbers are from commit `70906371`, so always locate code by function/symbol name. Work in your own fresh worktree cut from current `origin/main` (for web issues, run `pnpm install --frozen-lockfile` first). Declare the task class with `ai-task-gates start --class code` (or `deployment` for workflow files, `shared-db` if any `.sql`). Follow the step roles in the issue (`lead-only` vs `helper-ok`; delegation rules: https://github.com/popcre/ai-devops/blob/main/templates/system/model-tier-delegation.md). Open small PRs to `main`, never push directly to `main`, and verify ALL checks (including advisory `web tests` and `brain code quality`) pass before merging cleanly with plain `gh pr merge` (never `--admin` or `--squash`). Touch only the files your plan names; ask the coordinator first if you need another. Ask the coordinator for the Brain release slot before any Coolify drain or deploy. Never commit secrets, real staff names, emails, filenames, or company text to this public repo. Update the STATUS table on `#N` with commit SHAs, CI run IDs, or exact commands, sign every GitHub post with `ai-gh-signature`, and report back to the coordinator only when finished, blocked, or needing a decision or the release slot.

## 7. Constraints and gotchas in force

- The coordinator does **no fix work itself** and never lets two running helpers edit the same file.
- Never push directly to `main`; use short-lived branches and PRs. AI merges (plain `gh pr merge`, never `--admin` or `--squash`). Check advisory checks (`web tests`, `brain code quality`) too — not just the required `brain tests` check.
- Declare task class with `ai-task-gates start --class code` (use `deployment` for `.github/workflows/*`, `shared-db` for any `.sql`).
- Public repository: synthetic test data only; zero real staff names, emails, filenames, company data, or secrets.
- `apps/brain/Dockerfile` runs `uv sync --frozen --no-dev`, so `#2653` MUST update and commit `uv.lock` alongside `pyproject.toml`.
- Keep `apps/web/components/ui/*` untouched (`AGENTS.md` §4).
- Keep the Teams interview bot off (`#518`) while verifying `#2652`.
- Preserve every privacy guarantee in `apps/brain/tests/test_kept_log.py` during `#2656` (strictly sanitize `x-request-id` before writing to `brain.log`).
- 30-minute rule: no hold, wait, or stalled helper over 30 minutes — take back, split, or reroute immediately.
- Sign every GitHub post with `ai-gh-signature` (on Windows run via Python), and quote human-facing times in EST (`America/New_York`).

## 8. Access and environment

- GitHub CLI `gh` authenticated as `u2giants`.
- Credentials live in 1Password vault `vibe_coding` — reference by item title only, never values (see [docs/agents/12-credentials-and-environment.md](https://github.com/u2giants/theoracle/blob/main/docs/agents/12-credentials-and-environment.md)).
- Web verification: `pnpm install --frozen-lockfile && pnpm --filter @oracle/web test && pnpm --filter @oracle/web typecheck && pnpm --filter @oracle/web lint && pnpm --filter @oracle/web build`.
- Brain verification: `cd apps/brain && uv sync && uv run pytest <file>` with local Postgres (`pgvector`) + FalkorDB, or push branch for `Brain CI`.
- Deploy targets: Vercel auto-deploys `main` (`https://oracle.designflow.app/version.json`); Coolify runs `ghcr.io/u2giants/theoracle-brain:<sha>` via `BRAIN_IMAGE_TAG` ([docs/deployment.md](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md)).

## 9. Open questions and risks

- **Multi-coordinator file contention:** Four review tracks (`#2101`–`#2110`, `#2263`–`#2270`, `#2643`–`#2649`, `#2278`–`#2307`) share this repository. Checking open PRs before launching every helper is mandatory.
- **`#2652` SDK compatibility:** Exact `@microsoft/agents-*` minor versions and Next.js 16.5.3 / Node 24 bundling must be verified in Step 1 before removing `botbuilder`. Existing stored `conversation_ref` JSON rows in Postgres must stay compatible.
- **`#2661` exact TS error count:** Unmeasured during the audit because the worktree had no `node_modules`; Step 2 enforces a `>30 files` stop-and-ask trigger.
- **`#2651` `SIGTERM` shutdown behavior:** Verify `uvicorn.run` returns cleanly into `finally: close_pools()` in a quick container/subprocess check during Step 2 (Postgres TCP keepalives backstop hard kills).
- **Order decision (December 25, 2026):** High-severity concurrency/security/EOS-SDK fixes first (Wave 1), then sequenced Medium framework/config/logging/error/cancellation fixes (Wave 2), then Low idiom & strict-typecheck cleanups last (Wave 3).
