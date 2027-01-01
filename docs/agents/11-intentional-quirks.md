---
summary: "AGENTS.md section 11: intentional quirks and non-obvious decisions, each with looks-like, actually, why and do-not-change notes."
kind: living
status: current
read-when: code looks wrong, duplicated or odd and you are about to change it
---

<!-- Privacy rendering: infrastructure references are non-executable publication placeholders. Original Git blob 01fbd5ed7cd3c947744cc7121b533254cb20a9dd at ab73ef791ad48f187fa5d2998428aec99ce6bd82; exact originals are retained in the #27 private custody archive. No obligations, authority, timing or acceptance are changed. -->
<!-- Moved verbatim from AGENTS.md (issue #22). AGENTS.md is the router. -->

## 11. Intentional quirks and non-obvious decisions

Every section has a `Code:` line with the files or names it protects, or `Code: none` and a reason. An item with a slash is a path that must exist; any other item must appear in the code. `scripts/check-quirks-code-refs.py` checks this. When you remove the code, move its section to [retired quirks](../history/retired-quirks-2026-12.md).

### Answer support

Code: `_verify_support`, `_global_answer`, `_global_passages`, `GLOBAL_CITATIONS_PER_SENTENCE`

For #768, the answer verifier supersedes the original H1 display rule. A
sentence without verified support moves to the answer's unknowns after at most
one rewrite. The answer retains citations only for sentences that remain.
Company-wide citations pair a source with the exact finding supplied to the
model and are limited to three per sentence. Since PR #1305, `_global_answer`
also retrieves map-wide verbatim `PASSAGES`/`QUOTES` (`_global_passages`) so
cross-company detail queries cite verbatim chunks alongside report findings,
`_verify_support` opens a partly supported answer with a fixed "couldn't verify
a complete answer" line and drops the model's own abstention text, and local/hybrid routing
searches map-wide when confidence is low or only `executive-company-wide`
matched.

What is left after a removal is only tidied (`brain/answer/tidy.py`, #520): a
dropped first sentence hands its list number on (without its `##` or unclosed
bold), a list that lost an item is numbered again (unless the cited source gives
those numbers or the answer refers to one, as in "item 3"), a heading left with
no text goes, and a sentence that now opens a line starts with a capital. A
semicolon still ends a sentence, so each half is checked against its own source.
`e.g.`, `i.e.`, `vs.` and `approx.` are rejoined in the answer only: the shared
splitter also cuts stored chunks and the private filter's lines. Each refused
rewrite logs its guard as one word (`rewrite refused:`).

Since #1920 each sentence goes check, rewrite and re-check on its own, in the same
`SUPPORT_PARALLEL` workers, so one slow sentence does not hold the others' next
step. The verdict rules and text order are unchanged. Above
`SUPPORT_PARALLEL_MAX` sentences the three separate waves remain, because that
path stages the first checks by elapsed time.

Oracle 2 and the old workers were removed in #398 (2026-11-04). The quirks that described them are kept in [retired quirks](../history/retired-quirks-2026-12.md).

### One employee can have many auth identities

Code: `packages/db/src/schema.ts`, `employee_identities`

Looks like:
The old employee auth columns are gone, so identity data may look missing from `employees`.

Actually:
`employee_identities` is the real auth-link table. Production migration 98, a second full migration run, and post-drop protected-login proof all passed in release `30eed14`.

Why:
One person may log in through Google and Microsoft 365 and still be the same employee.

Do not change because:
Collapsing back to one auth identity per employee breaks real user linkage and RLS helpers.

### Employee removal is soft-disable, not hard delete

Code: `updateEmployeeAccess`, `apps/web/app/admin/employees/_components/employee-access-form.tsx`, `disabled_at`

What changed:
Admin -> Employees exposes Disable/Re-enable controls backed by `employees.disabled_at`.

Why:
Employee rows are referenced by identities, department and directory roles, interviews, corrections, conversations, and the impersonation audit. Hard-deleting a person can break provenance and historical records, while `disabled_at` already blocks login/linking and active RLS helpers.

Future sessions should:
Use `apps/web/app/admin/employees/_components/employee-access-form.tsx` and `updateEmployeeAccess()` for GUI access changes. Do not add hard-delete employee buttons unless you first design archival/reference cleanup across all employee FKs.

### Teams transcripts: list them per user, never through the subscription address

Code: `apps/brain/brain/meetings/sweep.py`, `transcript_refs`, `getAllTranscripts`

Looks like:
The two `getAllTranscripts` addresses are the same thing, so one could be simplified into the other.

Actually:
To list a user's scheduled-meeting transcripts, call `users/{id}/onlineMeetings/getAllTranscripts(...)`, as `transcript_refs` in the meeting sweep does. `communications/onlineMeetings/getAllTranscripts` is only the tenant-wide **subscription** resource. A GET on it returns 404.

Why:
Found in production on 2026-06-24. The sweep skips a user on 400, 403 or 404, because an unlicensed account answers that way. A wrong address therefore looks like "no transcripts", with no error.

Do not change because:
Swapping the addresses silently stops the meeting list. If the list is suddenly empty for everyone, check the address and the app's permissions before believing it.

Supabase cutovers, the IPv6-only direct host and the old `.env.local` target: see [§12](12-credentials-and-environment.md). Scripts never use the session pooler (port 5432); the brain owns it. Read production through the Supabase connection and write through transaction mode (port 6543).

### Hand-written SQL migrations are authoritative for constraints, views, and data fixes

Code: `packages/db/src/migrate.ts`, `packages/db/migrations/sql/`, `apps/brain/brain/sql/`

Looks like:
Drizzle-generated SQL should be enough, so editing old generated files might be acceptable.

Actually:
Generated files cover schema DDL only. Constraints, RLS, views, and data migrations for the `public` tables live in `packages/db/migrations/sql/*.sql`. The `cmap` schema is separate: its SQL is in `apps/brain/brain/sql/`, and the brain applies it.

Why:
The migration runner applies generated DDL plus hand-written SQL in deterministic order.

Do not change because:
Editing old generated files breaks replay expectations and production drift recovery.

### The Drizzle snapshot does not match `schema.ts` — trim every generated migration

Code: `packages/db/src/schema.ts`, `packages/db/migrations/meta/0011_snapshot.json`, `packages/db/migrations/sql/15_employee_directory_roles.sql`, `packages/db/migrations/sql/61_departments.sql`

Looks like:
`drizzle-kit generate` compares `schema.ts` with the latest snapshot, so its output should be a fresh, legitimate migration.

Actually:
The two are far apart. The latest snapshot (`0011`) still lists 94 tables, nearly all from the system removed in #398, while `schema.ts` declares only the five `public` tables in use. A plain `generate` therefore also proposes to drop the tables it no longer sees, and to create `employee_directory_roles`, which hand-written SQL (`sql/15_employee_directory_roles.sql`) already owns. `departments` and `employee_departments` also came from hand-written SQL (`sql/61_departments.sql`).

Why:
Tables were added by hand-written SQL, and the old system was removed without a generated migration. Snapshots `0007` to `0009` were reconciled by hand for the same reason; `0008` and `0009` contain no SQL on purpose.

Do not change because:
Never commit the full output of a `generate`. Trim it to your own new objects, as `0007` was, before it is first applied or committed. After that a generated file is never changed. Committing the rest replays objects that exist, which breaks `pnpm db:migrate`, or drops tables nobody reviewed.

### Microsoft Graph Teams transcripts arrive after the call

Code: `apps/brain/brain/meetings/sweep.py`, `apps/web/app/api/teams/live/recall/route.ts`, `apps/web/app/api/teams/live/start/route.ts`, `recordFinishedTranscript`

Looks like:
The Oracle could "sit in" a Teams call and react live, or read the live transcript panel a bot can see on screen.

Actually:
Microsoft Graph exposes **no** live caption/transcript API, and Teams does not pipe spoken words into the meeting text chat. The Graph transcript path is therefore after-the-fact, and only if transcription was turned on. The brain lists both scheduled meetings and ad-hoc "Meet Now" calls (`users/{id}/adhocCalls/getAllTranscripts`) once an hour in `apps/brain/brain/meetings/sweep.py`. It stores and summarizes them; it never adds them to the Company Map by itself. The subscription helpers in `apps/web/lib/microsoft-graph.ts` have no caller today.

The optional Recall.ai path puts a bot in a live meeting (`/api/teams/live/start`). It is not live participation: `/api/teams/live/recall` ignores the running `transcript.data` events and records only the finished transcript, which appears on `/map/meetings`. The bot posts one fixed message when it joins and asks nothing.

Why:
Native live spoken awareness would require Microsoft media-bot infrastructure. Recall provides the audio and speech-to-text without changing Oracle's infrastructure.

Do not change because:
Do not confuse the two paths, and do not promise live reactions from either. Both end as a finished transcript in the brain's meeting list. Oracle then removes private talk and reads the rest (`apps/brain/brain/meetings/private.py`, owner Q115, 2026-12-24). The model comes from the `private_talk` seat on POP Admin, but each filter names the models that passed its own test (`tested_models` in `stage_chat`): any other choice or backup is refused and the text waits, on purpose.

### ESLint config imports eslint-config-next natively, not via FlatCompat

Code: `apps/web/eslint.config.mjs`

Looks like:
`apps/web/eslint.config.mjs` imports `eslint-config-next/core-web-vitals` and spreads it directly, instead of the `FlatCompat`-based pattern `create-next-app` generates.

Actually:
With `eslint-config-next` v16 + ESLint 9, the `FlatCompat` path throws `TypeError: Converting circular structure to JSON` (the bundled react config has a circular `configs` object). v16 ships a native flat-config array, so importing it directly is the working path. The old `.eslintrc.json` + `next lint` were removed (Next 16 dropped the `next lint` subcommand).

Do not change because:
Reverting to `FlatCompat` reintroduces the circular-structure crash; reverting to `next lint` breaks entirely (`next lint` no longer exists in Next 16).

### The Oracle MCP server is lazy-loaded on purpose — `tools/list` stays at five tools

Code: `apps/brain/brain/api/mcp.py`, `apps/web/app/api/mcp/[transport]/route.ts`, `apps/brain/tests/test_mcp.py`, `ORACLE_MCP_TOKEN`

Looks like:
`apps/brain/brain/api/mcp.py` keeps its real read-only operations in a hidden `CAPABILITIES` registry, and `tools/list` shows only five generic tools (`health`, `list_capabilities`, `tool_search`, `get_capability_details`, `invoke_tool`). It looks like indirection that could be simplified by registering each operation as its own MCP tool.

Actually:
This is the house lazy-loaded registry. Operations are found with `tool_search` / `get_capability_details` and run through `invoke_tool`. Keeping `tools/list` tiny means MCP clients that cache the first list never miss a capability; we do **not** rely on `tools/list_changed`. `apps/brain/tests/test_mcp.py::test_mcp_tools_list_exact_five_readonly` asserts the five. (The older Next.js `mcp-handler` server in `apps/web/lib/mcp/` was removed in #398; #768 Step 7.1 rebuilt it in the brain.)

Why:
The endpoint serves outside AI assistants and follows the house standard (same shape as `devops-mcp` / `synology-monitor`). It is strictly read-only and has its own token, `ORACLE_MCP_TOKEN`; `BRAIN_SHARED_TOKEN` is refused. A per-UTC-day call and spend ceiling (`cmap.mcp_usage`) stops answer-generating capabilities once hit; cheap lookups keep working.

Do not change because:
- Registering capabilities directly as MCP tools reintroduces the anti-pattern and breaks the test.
- The live endpoint is `/api/mcp/mcp`. The doubled segment is correct: `apps/web/app/api/mcp/[transport]/route.ts` is a thin pass-through to brain `/mcp` and accepts only `transport = mcp`.
- There are no write capabilities. Adding one needs a new plan step with a preview/confirm gate (`args.confirmed === true`).

### The Company Map brain speaks Chinese per employee; quotes and names never translate

Code: `apps/brain/brain/interview/strings.py`, `apps/brain/brain/sql/011_translation.sql`, `simplified_fold`, `normalize_name`, `pickText`

Looks like:
A `zh-CN` employee sees Chinese descriptions on the Map and gets Chinese bot replies, so it looks like the system translates content on read — or that a separate Chinese map exists for the Ningbo office.

Actually:
One brain, one map. Chinese lives in three bounded places (plan `plan_chinese_integration.md`, steps 2.1/1.3/1.1): (1) `brain/interview/strings.py` — every Teams-bot string written natively per `public.employees.locale`, with a per-thread pin (`cmap.teams_intake.lang`, migration `013`) when a Chinese opening message arrives from an English-locale employee; (2) the `cmap.translation` sidecar (migration `011`) — write-time companions (`description_en`/`description_zh`, `title_en`/`summary_en`) with English canonical prose kept in the existing columns and zh-CN rows rendered by the Map's `pickText` when the viewer's locale is `zh-CN`; (3) extraction and resolution keep names and quotes verbatim in their source language — `normalize_name` strips full-width punctuation but never rewrites text, cross-lingual identity is alias rows (`cmap.entity_alias.lang`, migration `012`), and Traditional folds to Simplified only inside match keys (`text_util.simplified_fold`). UI chrome stays English; interview questions for zh employees are translated once through the `interview_helper` seat and cached (`kind='question'`, migration `014`).

Why:
Quotes are evidence and must round-trip byte-for-byte; canonical names stay source-language so the map reflects the documents; native per-locale strings keep operational instructions ("say done" / 「完成」) unambiguous; one brain keeps Chinese and English knowledge as neighbours on the same map.

Do not change because:
Translating a quote breaks the quote validator; machine-rewriting canonical names into English splits identity; folding trad→simp into stored text rewrites evidence; a per-view model call makes the Map slow and non-reproducible; a Chinese map fork fragments the company picture. `china_imp.md` holds the retired claims-system design (principles only — its "Brain synthesis is English-only" line is what this layer replaces).

### Any `*.sql` change classifies as `shared-db` in ai-task-gates — database writes need the class redeclared

Code: `.ai-devops/task-gates.json`

Looks like:
Adding `apps/brain/brain/sql/00N_*.sql` (or any SQL file anywhere) is ordinary application code, so a `code` task declaration covers it and `ai-task-gates check --before database` should pass.

Actually:
The central ai-task-gates policy (`ai-devops/config/task-gates.json`, `default.paths`) maps `**/*.sql` and `**/migrations/**` to class `shared-db` (protected), and class `code` forbids the `database` action outright — only classes `shared-db` and `production` may perform database writes. The repo-local `.ai-devops/task-gates.json` maps only the canonical Drizzle path (`packages/db/**`) to `shared-db`, but resolution takes the strongest class per changed path, so any SQL file anywhere wins.

Do not change because:
This is the safety policy's generic SQL heuristic, and a repo-local declaration can only strengthen a class, never weaken it. The working procedure (verified 2026-10-28, Company Map Step 1): run `ai-task-gates start --class shared-db --base <branch-point>`, then `ai-task-gates check --before database` — it prints that the action may start and lists the gates it does not check mechanically (`local-tests`, `target-identity-proof`, `shared-db-branch-and-pr`, `claim-admission`, `canonical-oracle-migration-runner`, `migration-before-dependent-release`, `repository-workflow-compliance`, `drizzle-journal-drift-proof`), which must be honored in substance: run the tests, prove the exact database (host/user/project) immediately before the write, go through branch + PR, use the plan's own migration runner, touch no Drizzle journal files. Always pass `--base` explicitly: a stale recorded base silently widens the change set to hundreds of unrelated files and escalates the class to `deployment` or worse. Per `plan_oracle_company_map.md`, schema `cmap` is the application's own database — the `popcre/shared-db` claim-first workflow does not apply; if a gate ever demands shared-db-repository artifacts, stop and post the question on the step's child issue instead of guessing. No reviewer APPROVE is required for a database write (owner ruling 2026-10-14), but every other gate stands.

### Muse Ember 1.1 Meta API gating, chat sub-seats, and POP Admin *-direct/ routing (2026-12-09)

Code: `gate_payload_for_provider`, `strip_provider_prefix`, `apps/brain/brain/sql/066_muse_ember_sub_seats.sql`, `answer_global`, `interview_helper`, `interview_clarify`

1. **Meta `muse-ember*` parameter gating (`brain.llm.gate_payload_for_provider`)**: Meta's `muse-ember-1.1` defaults to `reasoning_effort="max"` (>30 s timeouts on small prompts) and consumes `max_tokens` for reasoning tokens, returning empty content on 200–800 token budgets. The Meta provider gate defaults `reasoning_effort="low"` (translating any explicit `reasoning.effort`) and floors integer `max_tokens` to `16000` for `muse-ember*` only — leaving `muse-spark*` untouched and still stripping OpenRouter's `reasoning` parameter.
2. **Chat & interview sub-seats (PR #1147, SQL `066_muse_ember_sub_seats.sql`)**: `answer` and `converse` previously covered mixed tasks. Three backwards-compatible sub-seats (`answer_global`, `interview_helper`, `interview_clarify`) split out with parent fallback (`answer` / `converse`) so `muse-ember-1.1` runs `flat`, `answer_global`, `interview_helper`, and `converse` while Haiku keeps `answer` (local/map/reply checks) and `interview_clarify`, and all 8 Luna seats stay on GPT-6 Luna. That is the choice of December 9, 2026; POP Admin AI Settings decides which model holds a seat now.
3. **POP Admin `*-direct/` prefixes & dropdown assignment (PR #1156, `u2giants/central_admin` PR #16)**: POP Admin writes `meta-direct/*`, `openai-direct/*`, and `anthropic-direct/*` model IDs to `core.ai_app_feature_assignment` (served via `core.get_oracle_ai_routing()`). Both `brain.llm` and `brain.llm_batch` accept and strip those prefixes alongside legacy direct prefixes so Oracle chooses models from POP Admin AI Settings dropdowns with zero hardcoded models. Keep `embed` unassigned in POP Admin so `cmap.model_seat`'s `voyageai/voyage-4-lite` 1024-dim lock stays intact.
4. **Blank table columns are left out of what the reading model sees (#2324, 2026-12-25)**: on a 60-column row that is almost blank, Muse Ember spends its whole token limit on hidden reasoning and answers nothing. `tables.without_blank_columns` trims only the text sent by `flat._frontier_flat`; stored text, search and the prompt fingerprint stay as they are, so do not move it into the stored passage or the prompt file (that would reread everything). [Test results](../../evals/bakeoffs/2026-12-25-blank-table-rows.md).

### Non-retryable LLM fallback and persistent provider rejection guards (2026-12-16, PRs #1745, #1757, #1822, issue #1751)

Code: `apps/brain/brain/route_guard.py`, `stage_fallback_model`, `apps/brain/brain/sql/081_model_route_guard.sql`

1. **Zero retries on non-retryable errors + 1× runner-up fallback (`brain.llm`, `brain.seats`, `brain.worker`)**: Non-retryable provider errors (`content_refused`, `content_filter`, `model_not_allowed_for_key`, HTTP 4xx with `retryable: false`, HTTP 200 `finish_reason=="content_filter"` / `message.refusal`) stop retrying immediately across `llm.py`, `relations.py`, `decisions.py`, `embed.py`, `resolve.py`, `vision.py`, and `worker.py`, log provider `request_id` and `error_code`, and try the stage's qualified 2nd-best model once (`seats.stage_fallback_model`). Oversized attachment errors (`413` / `invalid_attachment`) do not fall back.
2. **Persistent rejection guard + owner Teams alert (`brain.route_guard`, SQL `081_model_route_guard.sql`)**: On the first content/policy refusal (stage-scoped) or provider key/model disable (provider-wide `stage='*'`), Oracle immediately latches the stage onto its 2nd-best model in both memory and `cmap.model_route_guard` so subsequent calls never barrel through the rejecting provider across restarts, and sends one deduplicated 1:1 Teams alert to the owner via `/api/teams/bot/proactive` (`x-brain-token` + admin `x-user-id` from `public.employee_identities`). Inspect via `GET /models/route-guards` and clear via admin-only `POST /models/route-guards/{id}/clear`.
3. **Seat baseline after Dec 14–16 Straitly incident (#1751)**: `grade` and `contradictions` remain on `meta-direct/muse-ember-1.1` (where Ember beat Luna on both judges in the Dec 9 bake-off, whose [limits](../../evals/bakeoffs/muse-ember-1.1-2026-12.md) apply); `relations_messages`, `resolve`, `process`, `reports`, `recommend`, `intake_gate`, and `vision` are seated on `openai-direct/gpt-6-luna` in POP Admin, with `relations_messages` auto-guarded to Ember whenever Straitly refuses raw messages until cleared. This is the December 16 baseline; POP Admin holds the current seats.
4. **Every AI call names its job (#2101, 2026-12-24)**: send chat requests through `stage_chat` (`apps/brain/brain/stage_chat.py`), which always passes the stage, so the backup chosen in POP Admin for that job is used. Both senders in `llm.py` require `stage`, and `test_every_ai_call_names_its_stage` fails if a new caller skips it. Grading (`eval/run.py`) is the one direct caller: it never switches model, because a different grader would change scores without the answers changing.

### A billing refusal stops calls and costs no tries (2026-12-25)

Code: `credit_calls_blocked`, `probe_refusing_accounts`, `_requeue_billing_wait`, `billing_recovered`

- Once a provider refuses over billing, chat calls to it stop before they are sent, also when the stage has no backup left. After 5 minutes one call tests it: a real one, or a tiny one from the main scheduler. Any answer other than a billing refusal lets all calls through.
- The job goes back to the queue for 25 minutes with its tries unchanged, for as long as the refusal lasts. The first success closes the billing guard and queues those jobs at once. Every other error still fails after three tries.
- Muse Ember 1.1 (owner, 2026-12-25, Q135): Meta, then the same model through OpenRouter, only on hosts that keep no text, then the backup. The order is the POP Admin model route and stage backup, not code. A stage that a safety block already moved to Ember gets only the backup POP Admin names for it (`backup_for_moved_stage`), never the blocked model; with none named its jobs wait.
- The alert names each stage with no model left (`stopped_stages`).
- The embedding and decision-model senders on OpenRouter do not stop early; their jobs do keep their tries.

### Provider outcomes go through one worker and one connection (popcre/shared-db#8153, 2026-12-24)

Code: `ProviderReporter`, `ObservationStore`, `flush_observations`

- `report_observation` only adds to a queue (`apps/brain/brain/provider_reporter.py`): 1,000 reports, batches of 50, one thread, one held connection. Never open a connection per report. The shared login allows five; about 16 reports in one second once made the pooler retry refused connections 80 times a second for two minutes, 20,000 refusals a day.
- The settings read every five minutes (`_shared_ai_seats`) uses the same login, so one thread reads and the rest keep the last copy. Without that, 13 workers read at once after a restart and four were refused.
- A lost connection keeps its batch and retries (1 to 60 seconds). A full queue drops its oldest. `GET /health` → `provider_reports` counts `queued`, `sent`, `failed` and `dropped` since start-up.
- The shutdown flush (5 seconds) runs in the FastAPI lifespan, because uvicorn raises SIGTERM again before code after `uvicorn.run` executes.

Every request for the December DeepSeek Flash model through OpenRouter asks for 8-bit (fp8) hosts that keep no text. The default sits in _MODEL_HOST_DEFAULTS and is added by apply_to_payload when the request is sent, so a backup call to another model never carries it; a setting the caller names itself wins.

Evidence: apps/brain/brain/provider_registry.py

<!-- kb-decision {"id":"oracle.deepseek-hosts-deepseek-uses-8-bit-hosts-that-keep-no-text","kind":"incident","scope":"deepseek-hosts","authority":"application","date":"2026-12-30","status":"settled","source":"docs/agents/11-intentional-quirks.md#provider-outcomes-go-through-one-worker-and-one-connection-popcreshared-db8153-2026-12-24","terms":["DeepSeek","fp8","quantizations","zdr","OpenRouter hosts"],"bindings":[],"includes":["Every request for the December DeepSeek Flash model through OpenRouter asks for 8-bit (fp8) hosts that keep no text. The default sits in _MODEL_HOST_DEFAULTS and is added by apply_to_payload when the request is sent, so a backup call to another model never carries it; a setting the caller names itself wins."],"excludes":[],"exception_to":[],"supersedes":[]} -->

### Reports after a withdrawal are assembled, not rewritten; only the most-sourced topics per area are reported (#1921, 2026-12-22)

Code: `compose_fallbacks`, `L0_TOPICS_PER_AREA`, `retract_or_delete_source_data`, `invalidate_reports`

Looks like:
A department or company report that reads as a list of topic summaries, and tens of thousands of clusters with no level-0 report.

Actually:
When a source is withdrawn or retracted (mail, ClickUp, file), every report whose lineage holds it is blanked, and in the same transaction each blank department and company report is assembled from surviving reports that never used it (`communities.compose_fallbacks`, no model call). One source can sit in every topic report of a department, so when no clean report is left the parent is assembled from `cmap.decision_record` rows of other sources (title and summary only, never the quote). The next `communities` build rewrites it. Level 0 reports only `L0_TOPICS_PER_AREA` topics per department (24; 50 did not fit one run), ranked by distinct sources then size, so a build finishes within one run.

Do not change because:
Blanking alone left every department and the company empty for days, and reporting every cluster (about 21,000 at about 750 a run) never finished, so most departments never got a report. Every new path that retracts a source must go through `retract_or_delete_source_data` or `invalidate_reports`, or its text stays readable in reports.

### Answer searches: scope is tested per row, and word search ranks a bounded set (#1920)

Code: `_bounded_rows`, `LEXICAL_CANDIDATE_POOL`, `ENTITY_CANDIDATE_POOL`, `entity_embedding_bq_hnsw_idx`, `NAME_LOOKUP_SQL`, `NAME_SCAN_SQL`, `OPERATIONAL_EXACT_MAX_PASSAGES`, `apps/brain/brain/passage_index.py`

Never pass a department's entity ids into a search (`id = ANY(...)`): a
department holds hundreds of thousands and the query runs for minutes. Test
membership with `EXISTS`, so Postgres picks the index or the scope first.
Passage word search ranks only the `LEXICAL_CANDIDATE_POOL` matches nearest the
question, because a common word matches hundreds of thousands of passages; each
code is searched on its own so a date cannot crowd out an order number. Passage
and entity search statements run through `_bounded_rows`: their own timeout, and
a cancelled one loses only itself.

**Entity candidates come from a binary index (#1920, second release).** `_select_entities` takes `ENTITY_CANDIDATE_POOL` (1000) candidates from `entity_embedding_bq_hnsw_idx` (one bit per dimension), then ranks them by exact cosine distance. The full-vector IVFFlat index is 4 GB and could not answer within the limit while the worker was reading. Plain words are matched only among those candidates and the not-yet-embedded entities; codes and CJK terms still search the whole table, and names written in the question are still found by the alias match. Do not rank every word match again: just reading them took 10 s.

**The name word match fetches each candidate by key (#1920).** The `CROSS JOIN LATERAL ... OFFSET 0` in `_select_entities` is deliberate. Written as a plain join, Postgres read every name holding any question word through the word index first: 1.4-21 s, against 0.7-4.4 s by key, for the same eight matches in the same order.

**Names written in the question are looked up by the question's pieces (#1920).**
No ordinary index answers "which stored name appears in this question", and
testing every name is slow. So each piece of the question, up to 200
characters, is looked up as a name (`NAME_LOOKUP_SQL` in
`brain/answer/lexical.py`, `sql/143`); the few longer names are tested directly
(`sql/144`). `NAME_SCAN_SQL` tests every name (`sql/097`, `098`). It is used
until those indexes are built and for questions over 1,000 characters. Keep each
part's `WHERE` in step with its index.

**A rule-named origin is searched by key, not through the vector index
(#1920).** The rules name origins with very few searchable passages (20 of 1.25
million on 2026-12-24), and the index walk passed through its whole budget
looking for them: over 55 s on live, so those searches never returned.
`_select_operational` lists the origin's passages first and, up to
`OPERATIONAL_EXACT_MAX_PASSAGES`, compares each one (about 4 s cold). Other
passage searches still walk the vector index, which is larger than the database
server's memory: one walk took 21 s cold and 0.3 s warm.

**General passages can be searched one entry per distinct text (#1920, off by
default).** 45% of passages are copies, and the vector index stopped among them.
`brain/passage_index.py` scans every text's signature, re-ranks by vector, then
reads permitted passages. Deliberately no index on the signatures and no
permission stored beside them. Every question reads that whole table, so keep
its rows narrow; the scheduler re-reads it each minute to keep it in memory.
The other search arms still use the vector index.

A linked search whose documents hold more than FEW_PASSAGES passages asks for the department tagged chunks once, as a hashed set (_FUNCTION_SET), instead of the per-passage EXISTS: the planner estimated a few dozen passages for 14 documents and looked 7,227 up one at a time, 6.1 of 6.7 s on live on 2026-12-29. With the set form 8 long cases returned the same texts in the same order, the slow one in 0.8 s warm and 3.3 s cold.

Evidence: apps/brain/tests/test_passage_signatures.py

<!-- kb-decision {"id":"oracle.long-linked-passage-search-a-long-linked-search-tests-the-department-against-the-set-1920","kind":"incident","scope":"long-linked-passage-search","authority":"application","date":"2026-12-29","status":"settled","source":"docs/agents/11-intentional-quirks.md#answer-searches-scope-is-tested-per-row-and-word-search-ranks-a-bounded-set-1920","terms":["passages_linked","chunk_function","FEW_PASSAGES","department scope"],"bindings":[],"includes":["A linked search whose documents hold more than FEW_PASSAGES passages asks for the department tagged chunks once, as a hashed set (_FUNCTION_SET), instead of the per-passage EXISTS: the planner estimated a few dozen passages for 14 documents and looked 7,227 up one at a time, 6.1 of 6.7 s on live on 2026-12-29. With the set form 8 long cases returned the same texts in the same order, the slow one in 0.8 s warm and 3.3 s cold."],"excludes":[],"exception_to":[],"supersedes":[]} -->

## Questions come before background reading (#1920)

Code: `apps/brain/brain/questions.py`, `apps/brain/brain/db.py`, `brain_db_question_pool_size`, `apps/brain/brain/answer/answer.py`

- Questions (web and MCP) and `/health` use their own connection pool (`BRAIN_DB_QUESTION_POOL_SIZE`, `brain/db.py`). Every other API request uses a third pool (`BRAIN_DB_PAGE_POOL_SIZE`), chosen in the mail-privacy middleware, so background jobs cannot keep a page waiting. About 33 worker threads share the other 13, so a question otherwise waits for a connection until its searches time out.
- While a question is in flight, workers claim no new job (`brain/questions.py`); the interview lane is exempt. The wait is held in process memory and never lasts more than five minutes, however many questions overlap. A running job (a thread named `brain-*`) pauses at its next connection checkout under the same limit; a thread already holding a connection never pauses, so no transaction or lock is left waiting. Name a new job thread `brain-...`; never give that prefix to a thread a question waits on.
- Eval runs keep the old behaviour: they must not stall the jobs they share the process with.
- The ClickUp header backfill check runs every 15 minutes, not every minute: it reads about 200 MB to find, usually, nothing.
- ClickUp Docs are read once a day by themselves (`intake/clickup_docs_daily.py`, #3150). Its last success and its failures are kept apart from the ClickUp connector's own, so that a failing Doc never slows the collection of tasks. A run with one unread Doc is not a success; that Doc's pages may only lose access meanwhile, never gain it.
- The linked-passages search runs 40 documents at a time, strongest links first, within one statement's time limit. Finished batches are kept, so `skipped_passages_linked_timeout` can mean partial, not empty.
- Name recounts commit every 50 names and give up the entity-write lock between batches.

A report's question lists only the members its own words name, at most 20 (cmap.named_in). Which report it belongs to is the fingerprint of all the report's members, stored in cmap.question_list_key as the question is written; never match a report to a question by its list, which may be empty. Holding, restoring and the question clean-up use the fingerprint; hiding uses the sources. The old lists of waiting questions are kept in cmap.question_list_before_names.

Evidence: apps/brain/tests/test_question_names.py

<!-- kb-decision {"id":"oracle.report-question-names-a-report-question-is-its-report-s-by-fingerprint-not-by-its-list-1920","kind":"incident","scope":"report-question-names","authority":"application","date":"2026-12-31","status":"settled","source":"docs/agents/11-intentional-quirks.md#questions-come-before-background-reading-1920","terms":["question_list_key","named_in","entity_ids","fingerprint"],"bindings":[],"includes":["A report's question lists only the members its own words name, at most 20 (cmap.named_in). Which report it belongs to is the fingerprint of all the report's members, stored in cmap.question_list_key as the question is written; never match a report to a question by its list, which may be empty. Holding, restoring and the question clean-up use the fingerprint; hiding uses the sources. The old lists of waiting questions are kept in cmap.question_list_before_names."],"excludes":[],"exception_to":[],"supersedes":[]} -->

## Uploaded documents: two models label every pair of names (2026-12-23)

Code: `apps/brain/brain/extract/pair_relations.py`, `relations_second`, `pairs_one_answer`, `described_at_count`

- `extract/pair_relations.py` runs only for `origin IS NULL` sources with both the `relations` and `relations_second` seats filled. Emptying `relations_second` in POP Admin returns to one call per passage.
- Never show either model the other's answer or a proposed relation: a model shown an answer tends to approve it, which is why finding and labeling are separate.
- If one model's reply stays unusable, the other model's labels stand and `pairs_one_answer` counts them. The passage fails only when neither model answered for a pair.
- Changing any `relations_types.txt`, `relations_reread.md` or `relations_label.md` prompt changes the hash, so every uploaded document is due again. Results: `evals/bakeoffs/2026-12-23-document-relations-production.md`.
- Whole-corpus linking walks sources 200 at a time and remembers where it stopped (in memory). Do not turn it back into one join over a source kind: that ran past the statement timeout and stopped linking.
- A name's cached vector is keyed on `described_at_count`, not `updated_at`: recounts bump `updated_at`.
- The sender scan keeps each item's parsed facts in memory and reads only rows whose `xmin` changed. A restart reads everything once, pausing for questions.


## The shared brain token does not prove the Teams bot is calling (#2079, 2026-12-24)

Code: `apps/brain/brain/api/deps.py`, `require_service`, `apps/web/lib/brain-proxy-policy.ts`, `apps/web/lib/teams-service-url.ts`, `is_trusted_service_url`

- The web proxy attaches `x-brain-token` to every signed-in employee's request. "Service call" therefore means token present AND no `x-user-id`: `require_service` refuses anyone signed in, administrators included. Inside `api/deps.py` call `_check_token`, never `require_service`, as a plain function: its `x_user_id` default is a FastAPI `Header` object, which is truthy.
- `apps/web/lib/brain-proxy-policy.ts` is the second layer: it refuses `interview/teams/*`, dot segments and slashes inside a segment. A new service-only brain route must be added there too.
- Teams service addresses are matched to one exact Microsoft host, in `interview/inbound.py` on store and `apps/web/lib/teams-service-url.ts` on send, because the Bot Framework library sends the bot's token to any address it is given.

## Teams files: Oracle's own read right never counts (#2080, 2026-12-24)

Code: `apps/brain/brain/intake/message_files.py`, `file_audience`, `sender_access_not_proven`

- Oracle's Graph app can open every company file, so opening one proves nothing about the person who shared it. `file_audience` in `apps/brain/brain/intake/message_files.py` asks Graph first: a live company-wide link or all-staff grant, or the sender named on the item or owning its drive. Otherwise nothing is read and the gap is `sender_access_not_proven`.
- **Do not narrow this to company-wide files.** Albert decided it on 2026-12-24 (Q65, business rule OPS-13, `docs/owner-rulings.md`): Oracle may use a Teams file in answers to anyone, and nobody reads its text or sees its name. So a file only its sender may open is still read; `mail_privacy.py` does the hiding. A file its owner opened to the whole company counts even when the message holds the plain file address, because attached files carry that address and not the sharing link. The automatic change #2255 (for #2147) refused both and was closed for that reason.
- Access through a group counts as unproven, because the permission list does not say who is in the group. A refused file is a recorded gap, not a fault.
- The item is checked, judged and downloaded by the ids of one metadata reply. Do not resolve the pasted address again in between.

## Most email attachments are deliberately not read (#2047, 2026-12-24)

Code: `apps/brain/brain/intake/email_files.py`, `may_read`, `skip_unless_allowed`, `files_scanned_at`

Owner ruling Q66: an email's file is read only when the email's own text indicates that it helps
explain the company's operations or a business process. The rule is OPS-14 in the `popcre/shared-db`
business rules. `brain/intake/email_files.py` asks the cheap decision model before any download, about
the email's text alone: the subject and the file name are not evidence. After a yes, a second question
only takes out a file that is clearly something else, such as an invoice or one person's paper. Pasted
pictures stay in: many are screenshots of rules or tables. Teams and ClickUp files are not covered.

Owner ruling Q111 (same day): business reports attached to emails are read, all of them: forecasts and
budgets, sales sheets, retailer scorecards, performance, royalty and audit reports. Do not tighten the
wording so that they fail. For a report only, the subject and the file name count too, also when the
text is empty or says "see attached": a separate question asked after a no. A review finding that
asks for proof in the email's text for a report is wrong (#2470, undone by #2492 and restored). A new
name for the stored answer asks every file again, so do not rename it. Test reports, expense
reports, price quotes and other files still follow Q66.

Owner ruling Q155 (2026-12-25): manuals, guides and written instructions from customers, licensors,
carriers and testing companies are read, known by subject, file name or the start of the file, also
when the email's text is silent. Contracts are not, unless the text shows that they help. This last
question needs the start of the file, so an attached document that failed the other two is downloaded,
looked at and not kept. Do not go back to the name alone: of 35 files that looked like a guide by name,
only 7 did by their first page. `python -m brain.intake.judge_email_files ID ... --write` judges stored
refused files again and keeps only a yes. With `--by-hand` it allows a file a person looked at; that mark
(`email_file_by_hand` beside the answer) outlives later judging.

- Email files sent October 24 to November 23, 2026 with over 600 passages stop before the paid map step (owner
  ruling Q151: at most $25 for that month). They are stored, checked and searchable, `read` with a `held:` note in
  `read_error`. Every start of `classify_extract` meets the hold (`apps/brain/brain/intake/held_files.py`), so do not
  add a way around it. `python -m brain.intake.held_files` lists them, `--release ID` sends one on. The $25 itself is
  kept by releasing the emails in batches. Before such a file is searchable, one row for every different name beside a
  figure is shown to the check with its headings, whoever is named (Q126, Q157). If any may be pay, the file is held
  without passages instead of refused; `--pass ID` reads it after a person has looked. Do not limit this to staff names:
  freelancers and first names count too.
- The recovery (`recover_days`) parks mail sent before `PARK_BEFORE` in the statement that marks it: `files_scanned_at`
  is 2000-01-01, which means "parked on Q151, not opened". It is not a scan date. Do not mark first and park later: the next ordinary run would
  open up to 100 of them. A batch is released by setting the field back to `NULL`.
- `python -m brain.intake.held_files --sheets ID NAME ...` reads only the sheets of a workbook that a person chose
  (#2586); the rest never becomes passages. The choice is kept as `read_sheets` on the file's links and a later look at
  the email keeps it (`upsert_parent_link`). The chosen sheets still pass the private-paper check, a missing sheet name
  fails the read instead of reading everything, and a workbook closed as private stays closed until a person opens it.
- An unread file stays on `cmap.message_file` as `not_relevant:<reason>`. To judge an email again,
  clear `files_scanned_at` on its `cmap.intake_item` row.
- With no answer from the model, nothing is read. The sweep stops and the emails wait.
- `may_read` repeats the check in front of `read_source`, `classify_extract`, `relations` and decision
  extraction, for files stored before the check existed. The answer is kept per file and email as `email_file_text`
  on `cmap.source_parent_link.locator`. A refused file becomes `skipped` with `skipped:email_text`
  and keeps any passages it already has. A later email or Teams message that allows it queues it again.
- Files read before this check stay as they are.
- On 560 emails the wording was not tuned on, about 5% passed. A very low pass rate is expected.
- `cmap.relation_fact` holds each relation's fact key and source so the status recompute does not read the mention and passage tables. Only the recompute writes it. Writers just note changes in `cmap.relation_fact_dirty` (`sql/113`). Do not make a trigger lock or update existing rows: a relation writer and resolve could deadlock that way (#1920).
- The full relation status recompute reads about 5 GB, so start-up leaves it to a waiting or running projection job, which recomputes before it rebuilds. Do not add a minimum gap between recomputes: re-read rows from a replaced source are `current` until the next one, and a rebuild would put them in the map (#1920, #2466).
- The business-rules passage search reads the rule sources by key and compares each passage (`passages_rules` in `brain/answer/answer.py`). Do not return it to an `ORDER BY embedding` over the whole index: rules are a few thousand passages in over a million, and the walk read 144,000 pages to return four (#1920).
- `_origin_passage_ids` (`brain/answer/answer.py`) lists an origin's passages with `source_id = ANY(ARRAY(...))`, not a join: the planner expects far fewer sources than there are and walked the index of all 1.4 million passages. It needs `chunk_source_id_id_idx` (`sql/154`); without that index this form is the slower one (#1920).

## Private papers in email, chat and ClickUp files are refused or closed (#2047, 2026-12-25)

Code: `apps/brain/brain/intake/private_papers.py`, `closed_as_private`, `checked_file_sql`, `close_private_paper`, `hide_unchecked_files`, `apps/brain/brain/intake/check_stored_files.py`

- The message cannot show that a file is private, so the opened file itself is checked before any passage is
  stored: pay, personal tax, medical, retirement, employment, identity and personal bank papers, passwords and
  other login details, and any social security number. Unsure means refuse. With no answer from the model nothing
  is stored. Business royalty, sales and audit reports must still pass (Q111).
- A new email or chat file is removed and leaves the gap `private_paper:<kind>`. A ClickUp file, or any file
  that already has passages, is closed
  instead: `restricted`, nobody allowed, `quarantine_reason = 'private_paper'`, `file_check = 'private'`. The same
  bytes in another message never open it. To open a wrongly closed file, set `file_check = 'passed'` and
  `file_check_version = 'hand'` with the scope, or it is closed again. A pass given by hand always wins.
- `cmap.source.file_check` keeps the answer. `unreadable` (broken or almost no text) is never `passed`, and
  short words on a picture end there too. That is intended. `NULL` means not checked. A file read before the
  check is checked before its passages are used for names, relations or decisions.
- `cmap.worker_setting.hide_unchecked_files` is off by default. On, an email file of any kind, or a chat's PDF or
  picture, that has not passed is not shown and not used for answers. It changes no file, so off brings all back.
  `source_visible_sql` and `LIVE_SOURCE_SQL` carry it. Code that builds or keeps stored text passes
  `unchecked_files=True` or keeps its own filter, so the switch never clears or rewrites a report.
- A business paper is asked about once more when an amount stands near a pay word, also in its file name or the name of a sheet: one
  line with a named person's pay closes the whole file (Q126). A total for a company or department does not. The
  staff expense form with a salary filled in (`PAY_LINE`) is closed without asking, because the model passes it.
- Each file inside a ZIP, each sheet and each 4,000-character stretch of a document without sheets is judged by
  itself. One private part refuses the whole file, and it passes only when every readable part passes. A table is always asked
  about pay as well, because a staff sheet can hold only names, dates and amounts under any sheet name. That question starts with the
  file's name, which is sometimes the only place that names the person. A part with lines
  of broken signs is asked about once more without them, which can only close it. The file's name is not in the
  first question: tried on 200 private files, it let more of them pass. More than
  `MAX_PARTS` parts is `too_long`: refused, never passed unseen. After the check changes, raise `VERSION`;
  `check_stored_files --again tables` (or `all`) judges the stored files again.
- Bills and payment slips for one person's own work are refused too, and so is a contract that states what one freelancer charges, also under a one-person company's name (owner ruling Q157). A supplier or factory that is not one person passes.
- Email and chat conversations themselves are not covered. Of the ClickUp files,
  the switch above hides only `unreadable` ones that nobody looked at (`file_check_version = 'hand'`).
- `cmap.worker_setting.hide_refused_files` is off by default. On, a file whose email did not allow it (owner
  ruling Q66, `read_error = 'skipped:email_text'`) is not shown and not used for answers either, although its
  older passages stay stored. It works in the same places as the switch above, and an email that allows the
  file brings it back.

## AI cost totals are estimates and never stop a call (#520 H5, 2026-12-25)

Code: `apps/brain/brain/ai_cost.py`, `log_openrouter_call`, `ai_cost_daily`, `list_endpoints`

- `brain/ai_cost.py` counts every answered AI call in memory; one thread per process saves the totals to `cmap.ai_cost_daily` every 30 seconds. `record` must stay free of network and database work and must never raise.
- `log_openrouter_call` records chat, embedding and decision calls. `llm_batch.py` and `read/attachment_batch.py` read OpenAI batch files themselves, so they record there. A new route that skips the shared log must call `ai_cost.record`, or its money is missing from the health panel.
- `cmap.ai_cost_daily.stage` is the job's model setting, or the call's label when it has none. Decisions borrow the setting `relations_messages` and count as `decisions` since 2026-12-30 (`ai_cost.counted_as`); before that day they are inside `relations_messages`.
- The provider's own figure wins; otherwise the live OpenRouter list price of the vendor's standard endpoint, halved for batch and flex. `intake/spend.py` still uses the highest listed price, because a cap must trip early while a total must be close.
- A call with no figure and no listed price is counted as "not priced", never as zero.
- `record` never stops a call. The daily limit for all AI (`BRAIN_OLD_WORK_DAILY_LIMIT_USD`, Q202) only keeps old work queued. Old reading is told from new by the newest message in `cmap.intake_item`, never by `source.effective_date`: that is the day a conversation began, so an answer of today would wait (`daily_spending.py`).

## A recommendation can disappear by itself (#2263, 2026-12-25)

Code: `card_shown_sql`, `written_from_visible_sql`, `_already_decided`, `apps/brain/brain/sql/135_recommendation_known_sources.sql`

- A card is shown only while the reader may read every document its finding came from. Its status never changes, so it comes back when the documents can be read again. An administrator gets no exception.
- An empty `source_ids` on `cmap.recommendation` means "not known", and the card is hidden from everyone. This is so for cards written before December 25, 2026. Do not fill the list from the documents a card cites: other documents may have shaped its words.
- The words of a hidden card are not compared, embedded or sent to a model. A decided hidden card still blocks the same finding or problem in its area, by a key of the exact words (`finding_keys`, `problem_key`). A reworded repeat is not blocked: matching by documents also silenced other problems from the same documents (#3050).

## A password sent without a label is taken out before a message is stored (Q115, 2026-12-25)

Code: `strip_passwords`, `contains_secret`, `apps/brain/brain/intake/passwords.py`

- `screen` still blanks a whole message that labels its credential ("password: x"). `strip_passwords` handles the rest: a value on its own line, in the next message, or a login code. It removes only the value and leaves `[password removed]`.
- It runs where Teams and Outlook messages are fetched, before the intake lock, and again when a conversation is turned into a source, because older stored messages were never checked. A cleaned message is also saved clean: the model can answer differently next time, and an unchanged conversation must not get a new version.
- Everything read from ClickUp (tasks, pages, files, pictures) is cleaned in `read_source`, just before its passages are stored (`clean_passages`). The stored file keeps the value, so a passage must never be made from it another way.
- A private key is cut as a whole, without a model.
- The answers for stored conversations are kept in `cmap.private_check` (rule `password`) as places in the text, never as the value. When a stored message loses a value, the earlier versions of its conversation lose it too: passages, model answers and thread file. What was read from them loses it as well (`_clean_names` in `ingest.py`): a name that was the value leaves its entry and the entry loses that spelling, so the mark never stands on the Map as a name.
- A cheap word check picks the lines to ask about, so most messages cost nothing.
- When the model cannot be reached, or no model is set, the read fails and is tried again. When it answers but the answer is unusable, `_suspects` removes what the word check itself points at: one message must not stop a mailbox. That can cost a real number, so it must stay rare, and a re-read never saves such a guess over the stored message.
- Its errors never quote the reply, because the reply holds the password.
- The model takes item, order and price numbers for passwords, so its answer is not enough. A value goes only when something else speaks for a password too (`_goes`): a sign-in word in the same email (its history included) or the one before, or anywhere in a chat; a label such as "Pass:" on its line; an email address right before it; a chat message that holds nothing else; a symbol among letters and digits; small and capital letters with a digit in one word of 8 or more; or the word "code" with a value of at most 8 characters and no dash. Then a number of any shape goes: a password that stays in is worse than a lost number. With none of these, and a sign-in word further away in the conversation or an email that holds only the value, only a number of a known kind stays (`_is_known_number`: item, RFQ, price, order, date, tracking). In a conversation without any sign-in word the value stays: 282 such places read by eye on 2026-12-26 were business numbers, but for two that a label or "code" takes out. A message fresh from its provider also keeps only known kinds: its conversation is not there yet, and stored text is read by other steps before both are checked together. `numbers_back` can fetch such a number again. A message that is one word with a digit, dash or symbol is asked about without any word near it (`_LONE`). A version of the conversation that lost a value is not taken again when the value is put back, although its hash is that of its first text (`_lost_its_text`). The name of a picture inside an email is no reason to ask.
- The map rebuild copies the chunk and mention heaps block range by block range into temporary tables inside one repeatable-read transaction, then joins them (`brain/graph/project.py`). Do not fold it back into one statement (it held the disk while questions waited) or batch by id range (random reads: about 35 minutes live). A caller that holds its own transaction copies each table in one piece, because ranges are only safe on one snapshot. The last join runs over hash partitions of those temporary tables, the load stops above `LOAD_MAX_TEMP_BYTES` so it cannot fill the database disk, and the pauses for questions are capped per load, so the snapshot does not hold up vacuum for long (#1920).

## Private talk is cut from a conversation, not from the stored message (Q126, 2026-12-25)

Code: `drop_private`, `check_stored`, `apps/brain/brain/intake/private_talk.py`, `_withdraw_uncut`, `_must_check`, `handle_cut_private_messages`, `apps/brain/brain/sql/153_private_check.sql`

- A decision model looks first (`apps/brain/brain/intake/first_look.py`, owner, 2026-12-30): "this filtering should be done by decision models". One yes or no question covers a stretch of a conversation, or the removed lines beside report lines. Only a clear no is taken without Ember, which alone marks the exact lines: line by line every decision model tested missed private lines or cut business. Ember reads the text itself when the look fails, the `decision` seat is not the tested model, no host that keeps no text is certain, or the text speaks of a password. It rereads one in ten clear answers; `cmap.private_check` rule `first_look` counts what it then found (`marks.found`) and never holds text. Report text about to be stored, the whole-conversation question and the deleted-mail question have no first look, because it was not tested on them. The costs of both count toward the month's limit. Test and cutoffs: evals/bakeoffs/2026-12-30-decision-models-private-talk.md
- The cut happens when a conversation becomes a source, for email, Teams chats and ClickUp notes. `cmap.intake_item` keeps the full message, so a wrong cut can be undone. Nobody can open these messages (`mail_privacy`).
- An email or Teams conversation that had a private line gets one more question (`private_whole.md`): is it as a whole about somebody's private matter? "whole" and "unsure" leave no source, because a cut by line misses some lines in just these. This is the coordinator's reading of Q126, not new words from Albert. A conversation with work worth keeping only loses its lines, and so does every ClickUp task. The stored run lists both groups (`whole_threads`, `unsure_threads`). Somebody's own insurance, home, car or purchases are private too; insurance, cars and purchases of the company, public holidays and closing days are business. One answer near the line is partly chance, so the question is asked three times (`_ask_whole`): two "lines" keep the conversation, anything else leaves it out, and the stored run lists every one with unequal answers for reading by hand (`split_threads`). Test: evals/bakeoffs/2026-12-31-whole-conversation-private.md
- A fixed rule removes a social security number anywhere, and a bank number in a conversation where the model marked pay, tax, retirement, bank or hiring (`_number_marks`). Elsewhere bank details are a supplier's and stay. What one freelancer charges is private too (`freelance`, owner ruling Q157): the amounts go, the project details stay, and so do links, because they mostly open artwork. A charge goes from every line that names it with a currency or a rate word (`_charge_copies`); a bare number only where it was marked or beside a copy that goes (it can be a quantity). A telephone number in a marked line goes in every copy too (`_phone_copies`; a number right after a word such as PO, order or invoice is none), unless a business signature shows it; the log counts those.
- `cmap.private_check` keeps each answer by the hash of its question: line numbers and kinds, or the outcome about the whole conversation as line 0 and its three answers after it, never text. This saves money, and it keeps an unchanged conversation at the same version. A change to the prompt asks everything again, at the full price.
- Only a version that was cut has `cmap.source.private_cut`. Every other version may still hold the private lines, also one that an older wording of the rule passed, so they are withdrawn without `replaced_by`. Facts and descriptions built on them go too, until the clean version has been read.
- A report built on them is not thrown away at once when there is a cut version: it is taken off view (`cmap.held_report`, its questions with it) and job `check_held_reports` asks whether it says or implies any line of those versions that the cut version lacks, with the lines beside it (`brain/intake/private_reports.py`, `brain/prompts/private_report.md`, #1921). The report is asked once, with its lines and the removed sentences numbered: which report lines say or imply which removed sentence about a person. Only the private part of a removed sentence counts: the ordinary business in it (who sent something, a go-ahead, a design change) matched half the report when it did. A line counts only when the reply also copies the private words of the removed sentence and the words of the report line that repeat them, and code finds both where they are said to be (quote marks, dashes, emphasis, case and spacing aside); a missing or invented quote never removes a line, and neither quote is logged or stored. Without it, the business half of a removed sentence took out unrelated lines (55 of 56 cut lines were wrong on 2026-12-27). The named lines are left out (their findings and open questions with them), so is a line that repeats a removed sentence, and the report comes back citing the cut version and marked for rewriting. It stays blank when the title or summary is named, when the reply cannot be read, when a check fails or there is no money left, or on any other change to one of its sources. Lines are not judged by `read_record`: a department repeats what its topics say, so the record cannot show a report is clean. A source that only gave way to another copy (`replaced_by`) is no such change: `keep_replaced_reports` points the waiting report at the new copy (#520). The lines and the reply are never logged or stored; `cmap.private_check` keeps the numbers of the named lines under rule `report`, and its cost counts toward the same limits. A change to the prompt, the seat or its model needs the misses measured again first (`evals/bakeoffs/held-reports-2026-12.md`). For sources already closed without blanking their reports, queue the job with payload `{"closed": true}` to count and `{"closed": true, "write": true}` to hold and ask; a kept report lists the source in `cmap.community.cleared_ids`.
- A line that question names is asked about again, alone with the removed line it was named with (`confirm_line.md`), and stays only on a clear no: the first question often names a line that shares no more than the business (evals/bakeoffs/2026-12-29-confirm-a-named-line.md). A line named with a line of a source closed as private is cut with no second question, which asks only about private talk and would keep what a paper left out whole says about the company (Q126). The deleted-mail question has no second step. A subject that differs only in Re:/RE: is not a removed line. A removed sentence of three words and 12 characters or more, or one of 12 characters from a source closed as private, that a report repeats word for word is cut with no question. A shorter one is often a name or a job title in a signature, so its repeat only names the line, and a question written for repeats decides it (`confirm_repeat.md`); from 4 characters it is looked for as whole words (evals/bakeoffs/2026-12-29-confirm-a-short-repeat.md).
- A message found in Junk or Deleted Items withdraws its conversation before a version without it exists, so reports resting on it wait too (`held_report.removed`), until the conversation is rebuilt. The test is not the private one: a line goes when it rests on a deleted line and neither the rebuilt conversation nor another source it cites says it (`removed_report.md`, `removed_elsewhere.md`). A rebuilt version deleted from again keeps the report waiting for the next one. A conversation with no message left is never rebuilt, so its reports are asked at once, with every line of it as deleted (another source the report cites may still say it); a line only that conversation backs goes, the report stops citing it, one resting on nothing else stays blank, and a private cut made on it earlier is still asked as a private cut (#520). There, no money or no answer is no verdict: the report waits and a later check asks again (the full build queues one while there is money); only a reply unreadable twice, or a title or summary resting on a deleted line, leaves it blank. The private-cut check is different: without money it blanks (#3285). Lost access, erasure and every other withdrawal blank at once, a waiting report included. A file attached to the deleted message still blanks the reports citing it. A version that is not coming does not keep a report blank until the night (#520): when after 30 minutes every version it waits for is of a closed or withdrawn source, and its conversation has no read queued or running and is not marked for the sweep, the repair run writes it (`private_reports.LEFT_TO_REPAIR`), and a closing after the last repair gets a repair of its own. One with a version on its way is left alone, so it is not paid for twice.
- Such a removal leaves alone the reports resting on an attached file that another live message still carries (`_shared_files`): signature images hang off thousands of emails, and one junked message blanked them all. Lost access and erasure still blank. A file no other message carries is blanked as before.
- A topic waiting on that check is blank, so a build reads none of it, yet it still moves to the build's version (`_keep_returning_topics`), as does one already returned: moved back with the unchosen rows, its checked text is blanked at the end of the build or left in a version no answer reads (#1921, seen 2026-12-29). `_put_back` must not raise a topic to the newest version itself: a later build may have replaced it.
- Report text passes the private-talk and pay questions before it is stored (`brain/intake/report_check.py`, Q126 and Q157, #1921): the line question of `private_messages.md` over the title, summary, findings and open questions, then the paper check's pay and freelancer choice on any line that speaks of money. A finding or question that fails is left out; a title or summary that fails gets the report written once more, else it is not stored (`reports_refused_private` in the build's result). No answer, no storing. A composed stand-in (`compose_fallbacks`) repeats only recorded decisions that pass the same questions. Each build reads the newest 90 per department ahead (`read_stand_ins_ahead`) and keeps the ones that pass (`private_check`, rule `standin`), so a withdrawal fills a blank department with no paid call, even while the model cannot be paid for; a decision not yet read is never shown unasked (#1921). Each topic report also stores what it was written from (`community.read_record`: quote, relation, hand-off, disagreement, description and carried-title sources; `unrecorded` lists members whose description predates `entity.description_sources`). It is a record only: blanking still follows `source_ids` and `rewrite_sources`, and it survives blanking so a withdrawal can be counted against it; code-built hand-off lines are not asked when written. For text already stored, queue `check_held_reports` with `{"texts": true}` to count and price, `{"texts": true, "write": true}` to cut or blank. Misses were measured in `evals/bakeoffs/report-check-2026-12.md`.
- A name found only in documents some people may read is shown only to them. Code that shows a name by its id asks `visible_names` (`brain/visibility.py`); another spelling asks `alias_visible_sql`; a description asks `shown_descriptions`. The staff list counts as open. A role read from documents (`person_role_map`) comes from open ones only, because it appears on steps of other documents.
- Never close a document with SQL on `cmap.source`: its words stay in process steps, name descriptions, reports and digests. Close it through `brain/visibility.py` or `brain/intake/retract.py`. If it happened, queue `finish_closing` (`brain/intake/finish_closing.py`, #2263) with `source_ids`, `private: true` or `withdrawn_since`; it counts only, unless `act` is true, and with `until_done` it goes on by itself. A document that some people may still read is not closed: `closed` leaves it out, and `limited_names` clears only the shared descriptions of the names it mentions.
- `cmap.worker_setting.private_talk_since` decides which conversations are checked: those with a message collected after it. A conversation with an earlier version that was cut, or closed as private, is always checked, so no new version of it goes in unchecked. So is one that holds an email given back by `held_copies`, which keeps its old collection date.
- A conversation closed as private (`private_paper`) opens again only when the check cut something its closed version still held (`_stays_closed`). A hold is a future `cmap.intake_thread.ingested_at`: no walk takes the conversation, and only `cut_private_messages` still reaches it (`_held`). With nothing marked it stays closed, also with a new message. A closed ClickUp task that opens this way opens for everyone: closing it by hand wrote over any narrower audience.
- A source that is not open to everyone is not read for the Map, whatever `map_eligible` says (`closed_as_private`). Its reading job ends with `read_state` 'read' and no facts, so whoever opens such a source again must queue `classify_extract` for it.
- The stored ones take two jobs. `check_private_messages` asks the questions with a money limit, changes no source, and reports how many conversations would change and what reading them again costs. `cut_private_messages` with that job's id then cuts them, 300 at a time, because each new version sets off linking, map and report work. A conversation that changes while it is checked gets one more cut job (`again`), never an ordinary read, which does not check an old conversation.
- Some open sources have no conversation that leads to them, so those two jobs miss them. `check_private_messages` with `{"old_copies": true}` takes these (`apps/brain/brain/intake/old_copies.py`): a copy whose every message, by sender, time and full text, stands in open current conversations is listed as `covered` and withdrawn with `replaced_by`; any other copy is asked about and cut. `"limit": 0` only lists. A copy that was never read has no passages and stays as it is. Two readings of one text find different facts, so before a covered copy goes, each fact its cover lacks is written into the cover's passage that holds the quote (`apps/brain/brain/intake/moved_facts.py`); with no such passage the copy stays (`fact_without_a_place`). `cut_private_messages` with `{"bring_back": [ids]}` undoes a withdrawal.
- A ClickUp page is checked in `read_source`, where it becomes passages. ClickUp files and pictures have the private-paper check instead.
- A stretch the model gives no usable answer for is removed whole and asked about again next time. When $30 of a month is spent, a conversation with a new question waits and `/health` says so; the others go on. Unchecked messages are never stored as sources.
- The passage searches that need only the question start on a second connection while the graph step runs, and only the linked search and the steps after it wait for the graph (`_SearchBeside` in `brain/answer/answer.py`). Rows are merged by search, not by finishing order, so the passages and their order match a run one after another; do not merge them as they arrive. With no connection to spare they run after the graph step: never make an answer wait for one (#1920).
- `cmap.entity_vector` repeats each entity's vector in half precision, kept in the row (`sql/158`, `brain/entity_vector.py`): scoring entities by id on `cmap.entity` read about ten pages each, the copy one. A trigger keeps it, touching only the copy row of the entity being written, and readers use it only once the one-time fill has checked every entity. Do not store names, permissions or state in it: what may be shown is decided on `cmap.entity`. The fill locks with `SKIP LOCKED` so it can never deadlock with a writer (#1920).
- A report being written is refused only when a source it read is now withdrawn or closed to the company (`require_current_map_report_inputs`, #1921). A mail change that moves the version of a source still open does not refuse it. A closed source a department was allowed to read after the private-line check is refused once it changes again.

## Privacy check caches only non-source UUIDs (#2663, 2026-12-26)

Code: `apps/brain/brain/mail_privacy.py`, `_WithheldCache`, `clear_withheld_cache`, `withheld_ids`

- Graph and list responses carry thousands of entity and edge UUIDs under `"id"`, so `withheld_ids` keeps a bounded LRU (`_CACHE_MAXSIZE = 100_000`) of UUIDs proven absent from `cmap.source`, stamped with `(rights_version, clickup_spaces_key)`. Any change to either clears it atomically.
- Never negative-cache existing `cmap.source` rows (even open or retracted ones), never replace the stamp check with a time-based TTL, and never stop scanning `"id"` in `_walk`: `visibility.upsert_provider_source`, `visibility.release_provider`, and ClickUp parent links can turn an existing source withheld without bumping `rights_version` or `clickup_spaces`.
- `MailPrivacyMiddleware._screened` returns the original UTF-8 response bytes without calling `json.dumps` when `redact_mail` returns the parsed object unchanged and `result_publishable` passes.
- `clear_withheld_cache()` runs in `conftest.py` between tests so databases never share cache state.

## Entity relation lookups use `UNION`, not `OR`, and cap neighbours after visibility (#2289, 2026-12-27)

Code: `relation_ids_touching`, `apps/brain/brain/relation_lookup.py`, `MAX_NEIGHBOURS_PER_REL_TYPE`, `MAX_QUOTES_PER_NEIGHBOUR`

- An `OR` across `fm.entity_id` and `tm.entity_id` cannot use `mention_entity_chunk_idx` with `relation_from_mention_idx` / `relation_to_mention_idx`. `relation_ids_touching` looks up each side separately and combines them with `UNION` (never `UNION ALL`, so self-relations appear once).
- `get_entity` filters with `source_visible_sql` inside `visible_rels` before counting `neighbour_totals` or ranking with `MAX_NEIGHBOURS_PER_REL_TYPE` (50 neighbours per relation type, most supporting sources first) and `MAX_QUOTES_PER_NEIGHBOUR` (5 quotes per neighbour, `r.id` last so ties never swap). Hidden documents are neither shown nor counted.
- `entity-panel.tsx` shows `"showing X of Y"` whenever a relation type's returned list is shorter than its total.

## Entity scoring reads the half-precision copy on purpose (#1920, #2614)

Code: `_pool_distances_sql`, `_graph_context`, `apps/brain/brain/entity_vector.py`

- Looks like: `_select_entities` and `_graph_context` rank and apply the 0.25 floor on `cmap.entity_vector` (halfvec), so a score is not exact.
- Actually: measured on live, half against full precision over 30 questions: the same entities were chosen in 30 of 30; 6 entities crossed the floor, each within 0.00001; the largest score difference was 0.000037.
- Why: scoring by id on `cmap.entity` reads the vector out of line. Before the copy, 4,245 entities took 6.1 s and about 44,000 pages. Read with a cold cache on 2026-12-29, about 4,400 entities took 4.2 and 7.0 s from `cmap.entity` against 0.9 and 2.6 s from the copy, enough to decide whether the graph step finishes in time.
- Do not change: do not move these two reads back to `cmap.entity` to make scores exact. That was done once as an automatic review fix (#2919, finding #2629) and reverted. Permissions and visibility are still decided on `cmap.entity`.

## Report questions are matched on why first, entity lists after (#1920)

Code: `_SAME_ENTITIES`, `_ASKED`, `apps/brain/brain/intake/private_reports.py`

Now only fingerprints are compared (see "A report question is its report's by fingerprint"). The measurement below is why lists are never a join key.

cmap.open_question.entity_ids lists are large (about 2 GB in all on 2026-12-29), so a report join compares them as (q.entity_ids = h.entity_ids) IS TRUE after why has matched; a plain equality makes it a join key and every list is unpacked on every call. why has a hash index (sql/178) because it is free text that can outgrow a btree. Measured on live: one lookup 14.6 s and 2,066 MB read as a join key, 0.24 s and 8 MB with IS TRUE before the index.

Evidence: apps/brain/brain/sql/178_open_question_why_idx.sql

<!-- kb-decision {"id":"oracle.held-report-question-lookup-report-questions-are-matched-on-why-first-entity-lists-after-1920","kind":"incident","scope":"held-report-question-lookup","authority":"application","date":"2026-12-29","status":"settled","source":"docs/agents/11-intentional-quirks.md#report-questions-are-matched-on-why-first-entity-lists-after-1920","terms":["open_question","entity_ids","IS TRUE","held report"],"bindings":[],"includes":["cmap.open_question.entity_ids lists are large (about 2 GB in all on 2026-12-29), so a report join compares them as (q.entity_ids = h.entity_ids) IS TRUE after why has matched; a plain equality makes it a join key and every list is unpacked on every call. why has a hash index (sql/178) because it is free text that can outgrow a btree. Measured on live: one lookup 14.6 s and 2,066 MB read as a join key, 0.24 s and 8 MB with IS TRUE before the index."],"excludes":[],"exception_to":[],"supersedes":[]} -->

## A contradictions scan gives up pairs on purpose (#570, #3004)

Code: `COMPARED_WITH`, `apps/brain/brain/contradiction_pairs.py`

A contradictions scan does not reach every pair, on purpose. Each distinct sentence meets at most 3 earlier ones of the same name and date (COMPARED_WITH), those most likely to clash, so a late one always gets its turn and the questions grow with the statements. Reaching every pair was a reviewer's wish (#570); it left 27,000 questions waiting and scans without end (#3004). The rest (left_for_next_run) is only a number: never let it start a full scan. Of 37 known disagreements, 36 are still asked.

Evidence: apps/brain/brain/contradiction_pairs.py

<!-- kb-decision {"id":"oracle.contradictions-scan-pairs-a-contradictions-scan-gives-up-pairs-on-purpose-570-3004","kind":"incident","scope":"contradictions-scan-pairs","authority":"application","date":"2026-12-30","status":"settled","source":"docs/agents/11-intentional-quirks.md#a-contradictions-scan-gives-up-pairs-on-purpose-570-3004","terms":["contradictions","COMPARED_WITH","left_for_next_run","pair limit"],"bindings":[],"includes":["A contradictions scan does not reach every pair, on purpose. Each distinct sentence meets at most 3 earlier ones of the same name and date (COMPARED_WITH), those most likely to clash, so a late one always gets its turn and the questions grow with the statements. Reaching every pair was a reviewer's wish (#570); it left 27,000 questions waiting and scans without end (#3004). The rest (left_for_next_run) is only a number: never let it start a full scan. Of 37 known disagreements, 36 are still asked."],"excludes":[],"exception_to":[],"supersedes":[]} -->

## The Teams bot library holds back Zod, and three library overrides are deliberate (#2016)

Code: `package.json`, `apps/web/lib/teams-bot-adapter.ts`

- **Zod 3 stays inside `botbuilder`.** Do not force it to Zod 4 to clear the security alert: botbuilder 4.23.3 calls `.nonstrict()`, which Zod 4 removed, so the Teams bot would break. Our own code uses Zod 4.
- **`pnpm.overrides` in the root `package.json`** lifts esbuild, htmlparser2 and uuid, because their parent packages still ask for flawed versions. Remove an override only when its parent asks for a fixed version itself.
- **Check after a change here:** an unsigned message to the live bot route answers 500 with "Unauthorized Access" in the log. That is the normal refusal and shows that the library loads.

Zod 3 stays inside botbuilder because it calls nonstrict, which Zod 4 removed; the root pnpm overrides lift esbuild, htmlparser2 and uuid until their parents ask for fixed versions.

Evidence: package.json

<!-- kb-decision {"id":"oracle.web-library-overrides-web-library-overrides","kind":"incident","scope":"web-library-overrides","authority":"application","date":"2026-12-30","status":"settled","source":"docs/agents/11-intentional-quirks.md#the-teams-bot-library-holds-back-zod-and-three-library-overrides-are-deliberate-2016","terms":["zod alert","botbuilder","pnpm overrides"],"bindings":[],"includes":["Zod 3 stays inside botbuilder because it calls nonstrict, which Zod 4 removed; the root pnpm overrides lift esbuild, htmlparser2 and uuid until their parents ask for fixed versions."],"excludes":[],"exception_to":[],"supersedes":[]} -->

## A row repeated down a sheet is stored once, with a count (#2586)

Code: `_same_rows_once`, `apps/brain/brain/read/office.py`; `SAME_ROW_NOTE`, `apps/brain/brain/read/chunk.py`

- Looks like: a sheet or CSV passage holds fewer rows than its range says, and a line that is not a table row stands under one row: "(The row above stands 2500 times in all, in rows 3 to 2502.)".
- Actually: three or more word-for-word equal rows directly under each other are kept as one row and that note. Two equal rows stay two rows, and equal rows that are not neighbours all stay.
- Why: forms filled down empty lines gave thousands of equal passages (one quote sheet: 6,368 passages, 933 different). The count is of rows, not of passages: passages overlap by at least a row, so counting passages would be wrong and equal order lines could not be added up.
- Do not change: keep the note in the text, where every answer reads it, and keep `_ROW_START` in `private_papers.py` in step with it, or a figure in the last column stops being seen by the private check.

## A new reading never puts back what was taken out (#520, 2026-12-31)

Code: `apps/brain/brain/read/kept_marks.py`, `handle_read_source`

- Looks like: a source stands as `read` and still has a `read_error`, "the old passages stay".
- Actually: an old passage has a mark such as `[password removed]`, and the stored file shows something else at that place. The reading stops before it replaces the passages. They are good, so the source stays `read` for decisions, order facts and versions; only an extraction that had not finished goes on.
- Where too few words stand around the mark ("Kim:" and a mark), the short text must stand in the new text as often as before, so such a reading can also be stopped without need. The comparison is made again under the lock that replaces the passages, for a cut made in between.
- Why: passwords were once cut from the passages only, and a reading makes the passages from the file.
- Do not change: do not remove the check to get such a source read. Clean its stored file first (open issue labelled `reading-stopped`, count only; the ids are the `cmap.source` rows with that `read_error`), then read it again.
- A number put back on purpose is not stopped: it comes as a new version, which is a source of its own without old passages. Corrections by staff do not touch passages.

## Standing rules: a repeated notice is not a decision (#768, 2026-12-31)

Code: `apps/brain/brain/extract/standing_rules.py`, `apps/brain/brain/sql/192_standing_rule.sql`, `rule_of`, `settle`, `propose`

- Looks like: a message holds a clear instruction, but the decision list has no record of it, or a record of kind `rule` quotes another message.
- Actually: a quote that is an unbroken part of an approved wording is only noted in `cmap.decision_repeat`. One other word, another kind than `decision`, or a word of change within 80 characters ("from now on", "instead", "no longer") keeps it a decision.
- Why: half of 45,582 stored decisions were copies of one sample notice, each under the name of whoever sent it.
- Do not change: the rule is quoted only from a message everybody may open, and `settle` moves it in the step that closes or withdraws that message. Counts and dates are read per reader. Never copy them into the record.
- To decide on a proposal (the open issue labelled `standing-rule-proposal`, renewed by the nightly quality run): an AI chat reads the example records. It is a rule when many people send the same text as an instruction that always applies; a decision about one order, item or customer is not. Then the release owner queues a `decisions` job with `{"standing_rule": {"records": [ids]}}` for a new rule, plus `"rule": id` to add a wording to the `near_rule`, or plus `"decline": true`. Nothing becomes a rule by itself, and old copies stay as they are until the clean-up: a `decisions` job with `{"standing_rule": {"replace": N}}` lets the rules stand for up to N of them, and `{"standing_rule": {"restore": true}}` takes all of it back. A replaced copy keeps its words, passage and source; it is marked `superseded`, carries its `standing_rule_id` and has no search vector, because a marked copy left in the vector index takes the place of real hits. Approvals run one at a time, and each moves copies that its wording claims from another rule: on 2026-12-31 a notice that also stood inside a longer wording was booked under both rules.
- An approved wording stays in `cmap.standing_rule_text` after its last message is deleted; nobody is shown it. When a message is deleted because its text was private or held a password, delete the rows of that text there as well. When it was the rule's only wording, delete the rule in `cmap.standing_rule`: its wordings and repeats go with it, but its record stays, so delete the `cmap.decision_record` row of kind `rule` first.

## A new version of a conversation reuses the model answers about unchanged passages (#3085, 2026-12-31)

Code: `apps/brain/brain/reuse.py`, `_find_donors` in `apps/brain/brain/extract/flat.py`, `extract_source` in `apps/brain/brain/extract/decisions.py`, `_with_donors` in `apps/brain/brain/function_assign.py`, `_reuse_answers` in `apps/brain/brain/extract/relations.py`, `model_now` in `apps/brain/brain/llm.py`, `_queue_reread` in `apps/brain/brain/api/sources.py`

- Looks like: a passage has names, decisions and business areas, but no model call was paid for it. Its `cmap.extraction` payload holds `reused_from`.
- Actually: an earlier version of the same conversation had the same passage, and the same model had already answered the same question about it. That answer went through the normal checks and writing again. Rows are never copied, so dates, sender, access and withdrawal are those of the new version.
- Why: a reply makes a new version of the whole conversation, and about three of four passages in it were read before.
- Do not change: `payload.question` must hold everything the model was sent. An answer is refused when its version was withdrawn, closed or quarantined, when it was cut off or came from a passing stand-in model, or when somebody has since removed anything it produced. `payload.question` proves the first part; answers from before this change have none and are not reused.
- Which model counts: the one that would answer now. That is the seat's model, or the replacement named by an active row in `cmap.model_route_guard`. `model_now` uses the router's own rule and is read once for a job. A stand-in for one refused call, an outage or missing credit never counts. Setting or clearing a guard changes the question, so passages are read afresh unless the model that counts now has an earlier answer of its own.
- Message facts are asked about a window of several passages, with the names found in them and the list of people. The row on the window's last passage holds the answer for all of them: `passages`, and `facts` and `names`, the rows it stands on. One changed passage, neighbour, name or person means a fresh reading of the window. So does a fact that is withdrawn, in an open dispute or one a person decided, flagged on the review page, or corrected. A window that shares a fact with a window not saved yet keeps no `question`; it is read afresh next time.
- `cmap.extraction.model` names who really answered, for a message window every model that answered one of its passes. Message rows from before 2026-12-31 name the seat's model also when its stand-in answered.
- A removal is looked for in the answer's own line: the copies it came through, back to the fresh answer. One removal, or one copy that is gone, means one fresh answer; from then on that one serves, and versions older than it no longer count. A decision marked `superseded` was read rightly and does not count; `reverted` does.
- Two conversations with equal text share one version. The link from a conversation's own version proves it had that text, also when `decided_at` is NULL; what lies behind a shared version may be the other conversation's past and is not used.
- Keep `OFFSET 0` in the lookup. Without it the planner read all version links and all sources: 340,000 page visits for six conversations instead of 7,500.
- To have a source read again, use the reread in POP Admin: it marks `read_notes.read_again`, and no older answer is used. To have one passage read again, never delete its `cmap.extraction` row (an older answer would come back); mark the one row to be asked again, `UPDATE cmap.extraction SET prompt_hash = 'read_again' WHERE id = ...`, and queue the step. Stage `flat` has two rows for a passage, its names and its label: mark one, never both at once (the key allows only one).
- To count: `SELECT created_at::date, stage, count(*) FROM cmap.extraction WHERE payload ? 'reused_from' GROUP BY 1, 2`.

## A bare first name is joined to a full name only after a random sample (#520 G3, 2026-12-31)

Code: `apps/brain/brain/resolve/repair_write.py`, `count_repairs`

- **Looks like:** two entries, a first name alone and a full name, share a mail address or a request, so they are one
  person and can be joined.
- **Actually:** the first-name entry often holds several people. Names are linked over the whole company, while a first
  name means one person only inside a conversation or with one customer. The shared address proves one mention, not the
  thousands beside it. On December 31, 2026, four of the ten first-name entries sampled before a join failed, with 70 to 83% one person.
- **Rule:** before a `join` of a bare first name, draw random mentions of that name, at most one per document, over
  different customers: 60 for a very large entry, otherwise 20 to 30 or more. Join only when at least 95% are that person. Several texts of
  one mail thread are one proof. If it fails, leave the entry and use `move`, which goes by the document.
- **Order:** sample before the join, and before `accept`: `accept` removes the rows that `undo` needs, even within the
  14 days. After that only a `split` by spelling takes a wrong join apart.
