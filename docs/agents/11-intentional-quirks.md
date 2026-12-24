---
summary: "AGENTS.md section 11: intentional quirks and non-obvious decisions, each with looks-like, actually, why and do-not-change notes."
kind: living
status: current
read-when: code looks wrong, duplicated or odd and you are about to change it
---

<!-- Privacy rendering: infrastructure references are non-executable publication placeholders. Original Git blob 01fbd5ed7cd3c947744cc7121b533254cb20a9dd at ab73ef791ad48f187fa5d2998428aec99ce6bd82; exact originals are retained in the #27 private custody archive. No obligations, authority, timing or acceptance are changed. -->
<!-- Moved verbatim from AGENTS.md (issue #22). AGENTS.md is the router. -->

## 11. Intentional quirks and non-obvious decisions

### Answer support

For #768, the answer verifier supersedes the original H1 display rule. A
sentence without verified support moves to the answer's unknowns after at most
one rewrite. The answer retains citations only for sentences that remain.
Company-wide citations pair a source with the exact finding supplied to the
model and are limited to three per sentence. Since PR #1305, `_global_answer`
also retrieves map-wide verbatim `PASSAGES`/`QUOTES` (`_global_passages`) so
cross-company detail queries cite verbatim chunks alongside report findings,
`_verify_support` preserves `_abstention` at the top when `abstained` is true
even if cited background sentences also remain, and local/hybrid routing
searches map-wide when confidence is low or only `executive-company-wide`
matched.

Oracle 2 and the old workers were removed in #398 (2026-11-04). The quirks that described them are kept in [retired quirks](../history/retired-quirks-2026-12.md).

### One employee can have many auth identities

Looks like:
The old employee auth columns are gone, so identity data may look missing from `employees`.

Actually:
`employee_identities` is the real auth-link table. Production migration 98, a second full migration run, and post-drop protected-login proof all passed in release `30eed14`.

Why:
One person may log in through Google and Microsoft 365 and still be the same employee.

Do not change because:
Collapsing back to one auth identity per employee breaks real user linkage and RLS helpers.

### Employee removal is soft-disable, not hard delete

What changed:
Admin -> Employees exposes Disable/Re-enable controls backed by `employees.disabled_at`.

Why:
Employee rows are referenced by identities, messages, claims/evidence, documents, assignments, review events, and audit history. Hard-deleting a person can break provenance and historical records, while `disabled_at` already blocks login/linking and active RLS helpers.

Future sessions should:
Use `apps/web/app/admin/employees/_components/employee-access-form.tsx` and `updateEmployeeAccess()` for GUI access changes. Do not add hard-delete employee buttons unless you first design archival/reference cleanup across all employee FKs.

### Teams transcript ids + the getAllTranscripts PULL endpoint (don't reintroduce these bugs)

What changed:
Two non-obvious things in the scheduled-meeting transcript path (2026-06-24), both found by hitting them in prod:
1. `teams-transcript-ingestion` hashes a long derived transcript id to 32 chars for `client_message_id` (`deriveTranscriptId`). Scheduled online-meeting transcript ids are ~230-char base64 blobs; `teams:<id>:<n>` overflows `messages.client_message_id varchar(255)` and every insert fails. The full id is still kept in `metadata_json.transcriptId`.
2. The PULL endpoint for listing a user's transcripts is `users/{id}/onlineMeetings/getAllTranscripts(...)` — NOT `communications/onlineMeetings/getAllTranscripts(...)`. The `communications/...` form is the tenant-wide **subscription** resource only; using it for a GET silently 404s (and a swallowed 404 looks like "no transcripts", so the scan returns 0 with no error).

Why:
Both look like harmless simplifications but break ingestion/discovery for scheduled meetings specifically (ad-hoc "Meet Now" ids are short, so neither bug showed before).

Future sessions should:
Keep the id hashing (don't revert to the raw id) and keep the two endpoints distinct (subscription resource vs per-user pull). `getOnlineMeetingTranscripts` is also deliberately resilient — a first-page 403 throws (real access gap), but a request timeout or Graph's `startIndex=-1` nextLink 400 keeps partial results; don't make it throw on every non-404.

Supabase cutovers, the IPv6-only direct host and the old `.env.local` target: see [§12](12-credentials-and-environment.md).

### Hand-written SQL migrations are authoritative for constraints, views, and data fixes

Looks like:
Drizzle-generated SQL should be enough, so editing old generated files might be acceptable.

Actually:
Generated files cover schema DDL only. Constraints, RLS, views, and data migrations live in `packages/db/migrations/sql/*.sql`.

Why:
The migration runner applies generated DDL plus hand-written SQL in deterministic order.

Do not change because:
Editing old generated files breaks replay expectations and production drift recovery.

### The Drizzle snapshot was baselined at migration 0007 — some tables exist only via hand SQL

Looks like:
`drizzle-kit generate` wants to CREATE tables that already exist in production —
`departments`, `employee_departments`, `provider_batch_jobs`,
`provider_response_sessions` — plus columns like `documents.context`,
`model_runs.dispatch_mode`, `provider_cached_content.provider_metadata_json`.
After the macro-understanding rollout, it may also want to re-emit the
`source_outlines`, `source_groups`, `macro_relationships`, and
`source_coverage_findings` tables from `sql/79_macro_understanding.sql`.
It looks like a fresh, legitimate migration.

Actually:
Those objects were added to `schema.ts` and materialized via **hand-written
`migrations/sql/*.sql`** files, but were never captured in a *generated* Drizzle
migration, so the Drizzle snapshot can drift behind `schema.ts`. Migration `0007`
re-syncs the snapshot through the China bilingual layer, but its **SQL was
trimmed by hand** to only the genuinely-new objects (`claim_translations`,
`claims.source_lang`, `employees.locale`). Migration `0008_sour_agent_brand.sql`
is intentionally SQL-empty: it exists only to commit Drizzle's generated
`meta/0008_snapshot.json` after the macro tables were added to `schema.ts` by
hand SQL. The macro tables are deliberately owned by hand-written
`sql/79_macro_understanding.sql`; if a future generated migration includes them,
hand-trim or explicitly document the reconciliation instead of replaying
already-applied objects.

Why:
A fresh DB still gets those tables — the hand-written `sql/` files create them in
the migrate runner's step 3 (after generated migrations in step 2). So both paths
work: existing DBs already have them; fresh DBs get them from hand SQL.

Do not change because:
Do NOT "fix" a future `generate` by committing its full output if it re-emits
`departments`/`provider_*`/macro tables/etc. — trim those statements (they already exist) and
keep only your new objects, exactly as `0007` does. Re-emitting them breaks
`pnpm db:migrate` on every already-migrated database.

### Microsoft Graph Teams transcripts arrive after the call

Looks like:
The Oracle could "sit in" a Teams call and react live, or read the live transcript panel a bot can see on screen.

Actually:
Microsoft Graph exposes **no** live caption/transcript API, and Teams does not pipe spoken words into the meeting text chat. The Graph transcript path is therefore after-the-fact, and only if transcription was turned on. Ad-hoc "Meet Now" calls are reachable **only** through a `communications/adhocCalls/getAllTranscripts` change-notification subscription (beta endpoint; v1.0 rejects it), which is "listen going forward" — a transcript notifies only if the subscription existed before transcription started.

Live spoken participation now exists through the optional Recall.ai path: Recall provides the meeting bot and STT stream; The Oracle receives finalized `transcript.data` utterances via `/api/teams/live/recall`, writes them as `messages`, and posts only gated questions back to Teams chat through Recall.

Why:
Native live spoken awareness would require Microsoft media-bot infrastructure. Recall avoids changing Oracle's infrastructure by externalizing the Teams audio/STT transport while keeping Oracle's durable state in Postgres.

Do not change because:
Do not confuse the two paths. Graph is post-call evidence/backfill; Recall is live optional participation. Both must still write utterances to `messages` and let candidate-before-claim handle durable knowledge. See `docs/architecture.md` § "Teams transcript ingestion" and § "Teams live participation (Recall.ai)".

### ESLint config imports eslint-config-next natively, not via FlatCompat

Looks like:
`apps/web/eslint.config.mjs` imports `eslint-config-next/core-web-vitals` and spreads it directly, instead of the `FlatCompat`-based pattern `create-next-app` generates.

Actually:
With `eslint-config-next` v16 + ESLint 9, the `FlatCompat` path throws `TypeError: Converting circular structure to JSON` (the bundled react config has a circular `configs` object). v16 ships a native flat-config array, so importing it directly is the working path. The old `.eslintrc.json` + `next lint` were removed (Next 16 dropped the `next lint` subcommand).

Do not change because:
Reverting to `FlatCompat` reintroduces the circular-structure crash; reverting to `next lint` breaks entirely (`next lint` no longer exists in Next 16).

### The Oracle MCP server is lazy-loaded on purpose — `tools/list` stays at five tools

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

Looks like:
A `zh-CN` employee sees Chinese descriptions on the Map and gets Chinese bot replies, so it looks like the system translates content on read — or that a separate Chinese map exists for the Ningbo office.

Actually:
One brain, one map. Chinese lives in three bounded places (plan `plan_chinese_integration.md`, steps 2.1/1.3/1.1): (1) `brain/interview/strings.py` — every Teams-bot string written natively per `public.employees.locale`, with a per-thread pin (`cmap.teams_intake.lang`, migration `013`) when a Chinese opening message arrives from an English-locale employee; (2) the `cmap.translation` sidecar (migration `011`) — write-time companions (`description_en`/`description_zh`, `title_en`/`summary_en`) with English canonical prose kept in the existing columns and zh-CN rows rendered by the Map's `pickText` when the viewer's locale is `zh-CN`; (3) extraction and resolution keep names and quotes verbatim in their source language — `normalize_name` strips full-width punctuation but never rewrites text, cross-lingual identity is alias rows (`cmap.entity_alias.lang`, migration `012`), and Traditional folds to Simplified only inside match keys (`text_util.simplified_fold`). UI chrome stays English; interview questions for zh employees are translated once through the answer seat and cached (`kind='question'`, migration `014`).

Why:
Quotes are evidence and must round-trip byte-for-byte; canonical names stay source-language so the map reflects the documents; native per-locale strings keep operational instructions ("say done" / 「完成」) unambiguous; one brain keeps Chinese and English knowledge as neighbours on the same map.

Do not change because:
Translating a quote breaks the quote validator; machine-rewriting canonical names into English splits identity; folding trad→simp into stored text rewrites evidence; a per-view model call makes the Map slow and non-reproducible; a Chinese map fork fragments the company picture. `china_imp.md` holds the retired claims-system design (principles only — its "Brain synthesis is English-only" line is what this layer replaces).

### Any `*.sql` change classifies as `shared-db` in ai-task-gates — database writes need the class redeclared

Looks like:
Adding `apps/brain/brain/sql/00N_*.sql` (or any SQL file anywhere) is ordinary application code, so a `code` task declaration covers it and `ai-task-gates check --before database` should pass.

Actually:
The central ai-task-gates policy (`ai-devops/config/task-gates.json`, `default.paths`) maps `**/*.sql` and `**/migrations/**` to class `shared-db` (protected), and class `code` forbids the `database` action outright — only classes `shared-db` and `production` may perform database writes. The repo-local `.ai-devops/task-gates.json` maps only the canonical Drizzle path (`packages/db/**`) to `shared-db`, but resolution takes the strongest class per changed path, so any SQL file anywhere wins.

Do not change because:
This is the safety policy's generic SQL heuristic, and a repo-local declaration can only strengthen a class, never weaken it. The working procedure (verified 2026-10-28, Company Map Step 1): run `ai-task-gates start --class shared-db --base <branch-point>`, then `ai-task-gates check --before database` — it prints that the action may start and lists the gates it does not check mechanically (`local-tests`, `target-identity-proof`, `shared-db-branch-and-pr`, `claim-admission`, `canonical-oracle-migration-runner`, `migration-before-dependent-release`, `repository-workflow-compliance`, `drizzle-journal-drift-proof`), which must be honored in substance: run the tests, prove the exact database (host/user/project) immediately before the write, go through branch + PR, use the plan's own migration runner, touch no Drizzle journal files. Always pass `--base` explicitly: a stale recorded base silently widens the change set to hundreds of unrelated files and escalates the class to `deployment` or worse. Per `plan_oracle_company_map.md`, schema `cmap` is the application's own database — the `popcre/shared-db` claim-first workflow does not apply; if a gate ever demands shared-db-repository artifacts, stop and post the question on the step's child issue instead of guessing. No reviewer APPROVE is required for a database write (owner ruling 2026-10-14), but every other gate stands.

### Muse Ember 1.1 Meta API gating, chat sub-seats, and POP Admin *-direct/ routing (2026-12-09)

1. **Meta `muse-ember*` parameter gating (`brain.llm.gate_payload_for_provider`)**: Meta's `muse-ember-1.1` defaults to `reasoning_effort="max"` (>30 s timeouts on small prompts) and consumes `max_tokens` for reasoning tokens, returning empty content on 200–800 token budgets. The Meta provider gate defaults `reasoning_effort="low"` (translating any explicit `reasoning.effort`) and floors integer `max_tokens` to `16000` for `muse-ember*` only — leaving `muse-spark*` untouched and still stripping OpenRouter's `reasoning` parameter.
2. **Chat & interview sub-seats (PR #1147, SQL `066_muse_ember_sub_seats.sql`)**: `answer` and `converse` previously covered mixed tasks. Three backwards-compatible sub-seats (`answer_global`, `interview_helper`, `interview_clarify`) split out with parent fallback (`answer` / `converse`) so `muse-ember-1.1` runs `flat`, `answer_global`, `interview_helper`, and `converse` while Haiku keeps `answer` (local/map/reply checks) and `interview_clarify`, and all 8 Luna seats stay on GPT-6 Luna.
3. **POP Admin `*-direct/` prefixes & dropdown assignment (PR #1156, `u2giants/central_admin` PR #16)**: POP Admin writes `meta-direct/*`, `openai-direct/*`, and `anthropic-direct/*` model IDs to `core.ai_app_feature_assignment` (served via `core.get_oracle_ai_routing()`). Both `brain.llm` and `brain.llm_batch` accept and strip those prefixes alongside legacy direct prefixes so Oracle chooses models from POP Admin AI Settings dropdowns with zero hardcoded models. Keep `embed` unassigned in POP Admin so `cmap.model_seat`'s `voyageai/voyage-4-lite` 1024-dim lock stays intact.

### Non-retryable LLM fallback and persistent provider rejection guards (2026-12-16, PRs #1745, #1757, #1822, issue #1751)

1. **Zero retries on non-retryable errors + 1× runner-up fallback (`brain.llm`, `brain.seats`, `brain.worker`)**: Non-retryable provider errors (`content_refused`, `content_filter`, `model_not_allowed_for_key`, HTTP 4xx with `retryable: false`, HTTP 200 `finish_reason=="content_filter"` / `message.refusal`) stop retrying immediately across `llm.py`, `relations.py`, `decisions.py`, `embed.py`, `resolve.py`, `vision.py`, and `worker.py`, log provider `request_id` and `error_code`, and try the stage's qualified 2nd-best model once (`seats.stage_fallback_model`). Oversized attachment errors (`413` / `invalid_attachment`) do not fall back.
2. **Persistent rejection guard + owner Teams alert (`brain.route_guard`, SQL `081_model_route_guard.sql`)**: On the first content/policy refusal (stage-scoped) or provider key/model disable (provider-wide `stage='*'`), Oracle immediately latches the stage onto its 2nd-best model in both memory and `cmap.model_route_guard` so subsequent calls never barrel through the rejecting provider across restarts, and sends one deduplicated 1:1 Teams alert to the owner via `/api/teams/bot/proactive` (`x-brain-token` + admin `x-user-id` from `public.employee_identities`). Inspect via `GET /models/route-guards` and clear via admin-only `POST /models/route-guards/{id}/clear`.
3. **Seat baseline after Dec 14–16 Straitly incident (#1751)**: `grade` and `contradictions` remain on `meta-direct/muse-ember-1.1` (where Ember beat Luna on both judges in the Dec 9 bake-off, whose [limits](../../evals/bakeoffs/muse-ember-1.1-2026-12.md) apply); `relations_messages`, `resolve`, `process`, `reports`, `recommend`, `intake_gate`, and `vision` are seated on `openai-direct/gpt-6-luna` in POP Admin, with `relations_messages` auto-guarded to Ember whenever Straitly refuses raw messages until cleared.

### Reports after a withdrawal are assembled, not rewritten; only the top 50 topics per area are reported (#1921, 2026-12-22)

Looks like:
A department or company report that reads as a list of topic summaries, and tens of thousands of clusters with no level-0 report.

Actually:
When a source is withdrawn or retracted (mail, ClickUp, file), every report whose lineage holds it is blanked, and in the same transaction each blank department and company report is assembled from surviving reports that never used it (`communities.compose_fallbacks`, no model call). One source can sit in every topic report of a department, so when no clean report is left the parent is assembled from `cmap.decision_record` rows of other sources (title and summary only, never the quote). The next `communities` build rewrites it. Level 0 reports only `L0_TOPICS_PER_AREA` topics per department, ranked by distinct sources then size, so a build finishes within one run.

Do not change because:
Blanking alone left every department and the company empty for days, and reporting every cluster (about 21,000 at about 750 a run) never finished, so most departments never got a report. Every new path that retracts a source must go through `retract_or_delete_source_data` or `invalidate_reports`, or its text stays readable in reports.

### Answer searches: scope is tested per row, and word search ranks a bounded set (#1920)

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

**Names written in the question are read from their own index (#1920).** No
ordinary index answers "which stored name appears in this question", so every
name is read. From the 328 MB entity table that took 6.3 s of the name search's
8 s on a quiet database (2026-12-24) and the whole search timed out.
`NAMED_IN_QUESTION_SQL` (`brain/answer/lexical.py`) is two parts so each matches
a partial index (`sql/097`, `098`); names over 2,000 bytes do not fit an index
entry. Keep each part's `WHERE` in step with its index.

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

## Questions come before background reading (#1920)

- Questions (web and MCP) and `/health` use their own connection pool (`BRAIN_DB_QUESTION_POOL_SIZE`, `brain/db.py`). About 33 worker threads share the other 13, so a question otherwise waits for a connection until its searches time out.
- While a question is in flight, workers claim no new job (`brain/questions.py`); the interview lane is exempt. The wait is held in process memory and never lasts more than three minutes, however many questions overlap. A running job (a thread named `brain-*`) pauses at its next connection checkout under the same limit; a thread already holding a connection never pauses, so no transaction or lock is left waiting. Name a new job thread `brain-...`; never give that prefix to a thread a question waits on.
- Eval runs keep the old behaviour: they must not stall the jobs they share the process with.
- The ClickUp header backfill check runs every 15 minutes, not every minute: it reads about 200 MB to find, usually, nothing.
- The linked-passages search runs 40 documents at a time, strongest links first, within one statement's time limit. Finished batches are kept, so `skipped_passages_linked_timeout` can mean partial, not empty.
- Name recounts commit every 50 names and give up the entity-write lock between batches.

## Uploaded documents: two models label every pair of names (2026-12-23)

- `extract/pair_relations.py` runs only for `origin IS NULL` sources with both the `relations` and `relations_second` seats filled. Emptying `relations_second` in POP Admin returns to one call per passage.
- Never show either model the other's answer or a proposed relation: a model shown an answer tends to approve it, which is why finding and labeling are separate.
- If one model's reply stays unusable, the other model's labels stand and `pairs_one_answer` counts them. The passage fails only when neither model answered for a pair.
- Changing any `relations_types.txt`, `relations_reread.md` or `relations_label.md` prompt changes the hash, so every uploaded document is due again. Results: `evals/bakeoffs/2026-12-23-document-relations-production.md`.
- Whole-corpus linking walks sources 200 at a time and remembers where it stopped (in memory). Do not turn it back into one join over a source kind: that ran past the statement timeout and stopped linking.
- A name's cached vector is keyed on `described_at_count`, not `updated_at`: recounts bump `updated_at`.
- The sender scan keeps each item's parsed facts in memory and reads only rows whose `xmin` changed. A restart reads everything once, pausing for questions.


## The shared brain token does not prove the Teams bot is calling (#2079, 2026-12-24)

- The web proxy attaches `x-brain-token` to every signed-in employee's request. "Service call" therefore means token present AND no `x-user-id`: `require_service` refuses anyone signed in, administrators included. Inside `api/deps.py` call `_check_token`, never `require_service`, as a plain function: its `x_user_id` default is a FastAPI `Header` object, which is truthy.
- `apps/web/lib/brain-proxy-policy.ts` is the second layer: it refuses `interview/teams/*`, dot segments and slashes inside a segment. A new service-only brain route must be added there too.
- Teams service addresses are matched to one exact Microsoft host, in `interview/inbound.py` on store and `apps/web/lib/teams-service-url.ts` on send, because the Bot Framework library sends the bot's token to any address it is given.

## Teams files: Oracle's own read right never counts (#2080, 2026-12-24)

- Oracle's Graph app can open every company file, so opening one proves nothing about the person who shared it. `file_audience` in `apps/brain/brain/intake/message_files.py` asks Graph first: a live company-wide link or all-staff grant, or the sender named on the item or owning its drive. Otherwise nothing is read and the gap is `sender_access_not_proven`.
- Access through a group counts as unproven, because the permission list does not say who is in the group. A refused file is a recorded gap, not a fault.
- The item is checked, judged and downloaded by the ids of one metadata reply. Do not resolve the pasted address again in between.
