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

Oracle 2 and the old workers were removed in #398 (2026-11-04); quirks that described the deleted code were removed.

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

### All inference must go through `OracleAIClient`

Looks like:
It would be simpler for routes or workers to call provider SDKs directly.

Actually:
The provider adapters are the only supported inference boundary. They own prompt shaping, provider-native caching, reasoning translation, and usage normalization.

Why:
The project depends on provider-specific caching and structured-output behavior that generic wrappers and ad hoc calls hide.

Do not change because:
Direct SDK calls bypass context-pack logging, cache observability, route fallback, and consistent validation.

### Source outlines are not evidence

Looks like:
`source_outlines` and `source_groups` summarize a document, so it can be tempting to quote them or treat them as another evidence source.

Actually:
Source outlines are provisional macro guidance only. Durable claims still require exact quotes from messages or document chunks, and durable macro relationships cite approved claim IDs through `macro_relationship_claims`.

Why:
The Oracle's core guarantee is quote-level provenance. Outline prose can help the extractor notice source structure, but it is model-generated interpretation rather than source text.

Do not change because:
Letting outline prose validate quotes would create untraceable claims. Approved macro relationship helpers must continue to verify support claims are currently `approved` at read time.

### Log the actual AI result route, not only the planned route

Looks like:
The caller already resolved a route before calling `OracleAIClient`, so it can log that route in `model_runs` and `model_run_usage_details`.

Actually:
`ModelRouter` may dispatch to a non-primary approved candidate from the model pool. `OracleTextResult` and `OracleObjectResult` carry `routeId`, `provider`, `modelId`, `attemptedRoutes`, and `usedNonPrimary` after dispatch.

Why:
Cost/cache dashboards and model-routing debugging need the route that actually ran, while `model_run_attempts` preserves each candidate tried.

Do not change because:
Logging the pre-dispatch route hides non-primary dispatch and makes cache-hit/cost accounting wrong. New AI callers should use the result metadata when writing usage rows and call `logModelRunAttempts` / `logAllCandidatesFailedAttempts` for candidate visibility.

### Chat retrieval is deterministic, not AI-SDK tool calling

Looks like:
The chat route used to define `search_company_knowledge` and `check_open_gaps` tools, so re-adding `tools` to `providerOptions` might seem like restoring agentic retrieval.

Actually:
The native provider adapters do not execute Vercel AI SDK tool definitions from `providerOptions`. The chat route now performs retrieval deterministically before the model call and injects recent messages, open gaps, approved claims, and Brain snippets into prompt blocks.

Why:
All inference goes through raw provider adapters to preserve provider-native cache/usage fields. Passing AI SDK tools through this boundary looked useful but was decorative unless every native adapter learned tool orchestration.

Do not change because:
Reintroducing AI SDK tools in the chat route can create a false sense that the model is searching live. Add retrieval through `searchWithRetrievalPlan()` and prompt blocks, or implement tool orchestration explicitly inside the native adapter boundary.

### OpenRouter is enrichment-only

Looks like:
`openrouter.ts` and OpenRouter-related code mean inference still runs through OpenRouter.

Actually:
OpenRouter is only used to enrich the admin-side model catalog with pricing/capability metadata.

Why:
Inference requires native provider features and exact usage fields; catalog enrichment does not.

Do not change because:
Reintroducing OpenRouter into the inference path would erase provider-native cache and usage behavior that the rest of the system expects.

**DeepSeek inference is ALWAYS direct (policy).** `deepseek/*` routes run through
`DeepSeekAdapter` against `api.deepseek.com` (OpenAI-compatible, `DEEPSEEK_API_KEY`) —
NEVER OpenRouter. There is no OpenRouter inference adapter in `buildStandardAdapters()`.
`DEEPSEEK_API_KEY` must be set in EVERY environment that runs `deepseek/*` (Vercel chat +
the Trigger worker). If it is missing, `DeepSeekAdapter` is omitted at boot (loud
`console.error` in `standard-adapters.ts`) and any `deepseek/*` route fails to dispatch
and falls back to the next pool candidate. (`DEEPSEEK_API_KEY` was set in the PROD Trigger
env on 2026-07-09 via the Trigger management API + the Trigger PAT in 1Password; the
transcript summary now runs on `deepseek/deepseek-v4-flash`, live-verified worker
`20260709.1`.)

### Teams transcript ids + the getAllTranscripts PULL endpoint (don't reintroduce these bugs)

What changed:
Two non-obvious things in the scheduled-meeting transcript path (2026-06-24), both found by hitting them in prod:
1. `teams-transcript-ingestion` hashes a long derived transcript id to 32 chars for `client_message_id` (`deriveTranscriptId`). Scheduled online-meeting transcript ids are ~230-char base64 blobs; `teams:<id>:<n>` overflows `messages.client_message_id varchar(255)` and every insert fails. The full id is still kept in `metadata_json.transcriptId`.
2. The PULL endpoint for listing a user's transcripts is `users/{id}/onlineMeetings/getAllTranscripts(...)` — NOT `communications/onlineMeetings/getAllTranscripts(...)`. The `communications/...` form is the tenant-wide **subscription** resource only; using it for a GET silently 404s (and a swallowed 404 looks like "no transcripts", so the scan returns 0 with no error).

Why:
Both look like harmless simplifications but break ingestion/discovery for scheduled meetings specifically (ad-hoc "Meet Now" ids are short, so neither bug showed before).

Future sessions should:
Keep the id hashing (don't revert to the raw id) and keep the two endpoints distinct (subscription resource vs per-user pull). `getOnlineMeetingTranscripts` is also deliberately resilient — a first-page 403 throws (real access gap), but a request timeout or Graph's `startIndex=-1` nextLink 400 keeps partial results; don't make it throw on every non-404.

### Supabase project cutovers have platform integration surfaces

What changed:
The production Supabase project moved from Ohio (`PRIVATE_REFERENCE_SHA256_653f9df957f0c83b86b981047af863c26ed0d6834d758d4d335113fdba99c74b`, now `oracle.old`) to N. Virginia (`PRIVATE_REFERENCE_SHA256_9190ea2866aa7bf92e2806946d58e5728957851544cade4e900fa8436872652d`, `theoracle`) on 2026-06-20.

Why:
A Supabase project cutover is not just `DATABASE_URL` / `DIRECT_URL` / browser key rotation. Vercel, GitHub, Trigger.dev, Supabase Auth providers, Microsoft Entra redirect URIs/client secrets, Supabase.com project integrations, and Recall live-bot envs can all hold project-specific URLs or secrets.

Future sessions should:
Use `docs/deployment.md` "Supabase project cutover checklist" before declaring a cutover done. Vercel's Supabase integration may inject `SUPABASE_*` / `POSTGRES_*` env vars that this app does not read; the runtime still depends on `NEXT_PUBLIC_SUPABASE_*`, `SUPABASE_SERVICE_ROLE_KEY`, `DATABASE_URL`, and `DIRECT_URL`.

### The prod DIRECT host is IPv6-only — query prod via the session pooler from a local script

Looks like:
The 1Password "Supabase DB Direct URL - The Oracle (CURRENT PROD …)" `password` field (`postgres@db.PRIVATE_REFERENCE_SHA256_9190ea2866aa7bf92e2806946d58e5728957851544cade4e900fa8436872652d.supabase.co:5432`) is the obvious connection string to run a local Node/psql script against prod.

Actually:
That direct host now resolves to an **IPv6-only** address. A v4-only machine fails with `getaddrinfo ENOENT` (it resolved once mid-session, then stopped — don't trust intermittent success). Use the **session pooler** instead — same 1Password item, field **`oracle_session_pooler`**: `postgresql://postgres.PRIVATE_REFERENCE_SHA256_9190ea2866aa7bf92e2806946d58e5728957851544cade4e900fa8436872652d:<db-pw>@aws-1-us-east-1.pooler.supabase.com:5432/postgres`.

Why:
Username MUST be `postgres.<ref>` (plain `postgres` → `tenant/user not found`); the pool host prefix is `aws-1` not `aws-0` (Ohio was `aws-1-us-east-2`); the host is region-wide and the username's ref does the tenant routing. Don't guess the pool host — copy it from the Supabase dashboard **Connect → Session pooler**, or read the `oracle_session_pooler` field.

### Local `.env.local` still points at `oracle.old`

What changed / verified:
As of 2026-06-26, local `C:\repos\oracle\.env.local` still points `DIRECT_URL`,
`DATABASE_URL`, and browser Supabase URL at the previous Ohio Supabase project
`PRIVATE_REFERENCE_SHA256_653f9df957f0c83b86b981047af863c26ed0d6834d758d4d335113fdba99c74b` (`oracle.old`), not current prod
`PRIVATE_REFERENCE_SHA256_9190ea2866aa7bf92e2806946d58e5728957851544cade4e900fa8436872652d`.

Future sessions should:
Never run production migrations from the local env by default. Override
`DIRECT_URL`/`DATABASE_URL` with the current-prod 1Password item
`Supabase DB Direct URL - The Oracle (CURRENT PROD, theoracle,
PRIVATE_REFERENCE_SHA256_9190ea2866aa7bf92e2806946d58e5728957851544cade4e900fa8436872652d)` field `oracle_session_pooler`, then run
`corepack pnpm --filter @oracle/db migrate`.

### Diagram / flowchart image ingestion: the verbatim-quote vs relationship-claim tension

What changed (2026-06-25, worker `20260625.1`):
`document-ingestion` now chunks structure-aware (`chunkTextStructured`), gives images a 32k extraction window, and switches to a handoff-oriented prompt when the transcription looks like a diagram (`looksLikeDiagramTranscription`). This made extraction emit `dependency`/handoff claims instead of one shallow `process_rule` per box.

Actually (the trap):
A handoff claim ("After X, Y happens in dept Z") synthesizes an edge, but every claim's `exactQuote` must be a verbatim substring of ONE persisted chunk. It only validates if the vision transcription renders each edge as **one self-contained line** (`[A:"…"] --(Arrow:"cond")--> [B:"…"]`) AND the extractor quotes that whole line. When the vision pass instead splits an edge across two lines, the extractor paraphrases, the quote fails, and the claim is rejected — a re-eval of the test flowchart went 102 claims → **0** this way.

Why this is fragile:
The vision model is non-deterministic and prod's `default_vision_route` was set to `google/gemini-3.1-flash-image-preview` — an image-**generation** model, wrong for dense reading. One run produced a clean 13k-char single-line-edge transcription (claims validated); the next produced a truncated 2.5k-char split-line transcription (all claims rejected).

Future sessions should:
UPDATE 2026-06-29: prod vision is now `qwen/qwen3-vl-235b-a22b-thinking`, extraction is `google/gemini-2.5-flash`, and Trigger.dev prod is on worker `20260626.7`. The earlier 0-claim blocker was resolved by using strict-schema extraction models and removing silent fallback paths. Use real *vision* models only (never image-generation models), keep one-line-per-edge in `IMAGE_TRANSCRIPTION_SYSTEM`, and use `scripts/reevaluate-document.mjs` for guarded single-document re-evaluation.

### Model routing is fail-loud and pool-bounded

Looks like:
The admin-selected model in Admin → Settings is the one that runs. The `model_runs` row showing a different provider/model looks like the configured choice.

Actually:
Pipeline and auxiliary slots run through `resolveRouteCandidates(db, slot)`: the selected primary plus the approved DB pool, in order. If a model cannot dispatch, the router tries only the next approved candidate; if all candidates fail or a primary is unset, the call fails loud.

Why:
The old hidden fallback path could run an unapproved model and still report success. The approved pool is the only acceptable fallback chain because admins can inspect and edit it.

Do not change because:
Do not reintroduce route-level fallback IDs or worker hard-coded route constants. When debugging "wrong model ran," check `model_run_attempts` and the admin banner for failed primary or non-primary-success attempts, and confirm the provider's key/adapter is registered (`buildStandardAdapters` logs provider availability in prod).

### Explicit Vertex caches are tracked in Postgres

Looks like:
The adapter could rely only on in-memory cache handles.

Actually:
`provider_cached_content` is the cross-process source of truth for explicit Vertex cache lifecycle, and `provider_metadata_json` now also tracks cleanup metadata for temporary GCS-backed cache sources.
Document ingestion records one source hash per extraction window and calls
`releaseVertexExplicitCaches()` after extraction plus macro follow-up dispatch
finishes, scoped by `source_hash`, `cleanup_owner='document-ingestion-worker'`,
and `created_by_job_run_id`.

Why:
Workers and web requests run in different processes and time windows. Cache accounting and cleanup have to survive process boundaries.

Do not change because:
Process-local cache tracking leaks money and makes cache reuse/cleanup invisible. Do not add a generic "delete every cache for this document" cleanup; use the lifecycle row scope so another run's active cache is not removed.

### Qwen explicit chat cache state is intentionally not persisted

Looks like:
`provider_response_sessions` exists, but the Qwen chat path does not currently write it.

Actually:
The table remains available for a future provider session feature. Current Qwen calls use Chat Completions and provider-managed implicit prefix caching only.

Why:
The prior explicit-marker and Responses session-cache path had no recorded Oracle-shaped proof of repeat hits or net savings.

Do not change because:
Do not write Qwen session handles or advertise explicit Qwen cache control until a credentialed fixture proves repeat hits, usage accounting, and net savings.

### Batch API methods on the adapter contract are optional

Looks like:
`OracleProviderAdapter.submitBatch` and `retrieveBatch` are marked `?` (optional). Existing adapters (Anthropic, DeepSeek, Qwen) don't implement them. The interface looks half-finished.

Actually:
The methods are optional on purpose. DeepSeek has no native adapter batch path. Alibaba now documents an OpenAI-compatible Qwen Batch API, but Oracle's only tracked batch caller requires strict schema and Qwen supplies loose JSON mode. OpenAI, Vertex, and Anthropic implement both methods today; future adapters opt in only when they have a safe tracked caller and live proof.

Why:
Forcing every adapter to implement batch would either block adding new providers behind a 50%-discount feature, or paper over it with stub `submitBatch` methods that throw — both worse than the optional pattern. The runtime helper `supportsBatch(adapter)` is the feature-detection contract. See DECISIONS.md D14.

Do not change because:
Making `submitBatch` / `retrieveBatch` required on the interface would force the DeepSeek and Qwen adapters to throw at construction, which would break the per-provider `tryAdd()` boot in `buildStandardAdapters()` and silently disable both providers.

Anthropic batch specifics: each request is a `messages.batches.create` entry with `custom_id` + `params` (same shape as a sync `messages.create`); when `jsonSchema` is provided we attach the forced single-tool input_schema per-request (mirrors `generateObject`). Status maps `processing_status: ended` → `'completed'` and we stream `messages.batches.results(id)` to produce `BatchResultItem`s. Per-item `result.type` → success (`succeeded` — tool_use input or text), or failure (`errored` / `canceled` / `expired`). `providerMetadata` is `{}` — the batch ID alone is sufficient for retrieve.

### Two-phase batch worker — submit and drain are independent tasks

Looks like:
`claim-extraction.ts`, `claim-extraction-batch-submit.ts`, and `claim-extraction-batch-drain.ts` look redundant. The flag `extraction_dispatch_mode` toggles them, but all three are scheduled.

Actually:
Each task reads `settings.extraction_dispatch_mode` at the top and bails when it doesn't match its dispatch mode. So at any given time only ONE of (sync) or (submit + drain) is active. The drain task is always scheduled because it always needs to poll outstanding `provider_batch_jobs` rows even after the flag flips back to `'sync'` (any in-flight batches should still be drained, not orphaned).

Why:
The flag is read every cron tick — flipping it doesn't require a redeploy. The drain task running unconditionally ensures no orphaned batches when admin flips back to sync. Per-task short-circuit at the top is the cleanest gate.

Do not change because:
Removing the always-on drain task would orphan any in-flight Vertex/OpenAI batches if the flag flipped back to sync mid-stream. Removing the gate from the sync task would double-process in batch mode.

### Design file operations are not product/design workflow

Looks like:
Design-file naming, server organization, invalid filename characters, Photoshop/Illustrator file bloat, linked assets, packaging, and archive cleanup could live under `creative_design`, `product_development`, or `it_systems` because the design team and design tools are involved.

Actually:
They live in the dedicated top-level domain `design_file_operations`. That domain is for technical creative-file hygiene: keeping design files valid, lightweight, findable, compatible, packaged, versioned, and safe to share. Product/design workflow remains separate: concept intake, design assignment, proofs, approvals, revisions, production handoff, and product lifecycle state belong in `product_development`, `creative_design`, `licensing_approvals`, or `production_lifecycle`.

Why:
The same employees participate in both knowledge bases, but the user intent is different. "How should I name/save/store this file?" should not retrieve product approval/status claims. "Where is this product in design approval?" should not retrieve filename/server-folder rules.

Do not change because:
Collapsing these domains causes retrieval bleed between computer/file-management practices and the business workflow of designs/products moving through the company. Keep `design_file_operations` as its own retrieval target and preserve its negative boundary against product workflow domains.

### Operations systems are not generic IT support

Looks like:
ERP, CRM, PLM, Google Sheets, and integration work could all live under `it_systems`.

Actually:
Business-system data-flow knowledge lives in `operations_systems`. That domain covers ERP/CRM/PLM workflows, field mapping, source-of-truth rules, validation, and integrations such as moving OrderList, MasterData, and TaskList from Google Sheets into Designflow PLM. Generic account access, password resets, permission troubleshooting, and system administration remain in `it_systems`.

Why:
The Oracle needs to guide operational integration decisions, not just answer technical support questions. "How do I log into Designflow?" and "Which MasterData fields become Designflow PLM item fields?" should retrieve different evidence.

Do not change because:
Collapsing `operations_systems` back into generic `it_systems` makes business-process integration knowledge compete with IT support noise and weakens retrieval for ERP/CRM/PLM data migration work.

### Business Process is for cross-functional workflow overviews

Looks like:
`business_process` could become a vague "company process" bucket for anything operational.

Actually:
It is only for end-to-end workflows, operating-model explanations, and handoffs that span multiple departments. A claim can and should carry `business_process` plus narrower domains like `licensing_approvals`, `product_development`, `production_lifecycle`, `customer_ops`, `logistics_shipping`, or `finance_pricing` when those areas are materially involved.

Why:
Broad questions such as "how does the overall company process work?" need to retrieve overview claims without losing department-specific facts.

Do not change because:
Mapping cross-functional extraction output back to `customer_ops` buries companywide workflow knowledge under a single department and makes broad process queries unreliable.

### Training enablement is not people/org ownership or HR records

Looks like:
Training people to do their jobs could live under `people_org` because it involves employees, departments, roles, and onboarding.

Actually:
Job-training knowledge lives in the dedicated top-level domain `training_enablement`. That domain covers onboarding plans, role-specific training checklists, SOP learning paths, work instructions, shadowing, cross-training, skill checks, and refresher training after workflow changes.

Why:
The retrieval intent is different. "Who owns onboarding for the design team?" is an ownership/org question. "What checklist should a new design hire follow to learn proof setup?" is training enablement.

Do not change because:
Collapsing `training_enablement` into `people_org` makes procedural learning material compete with org charts, escalation paths, and ownership facts. Keep sensitive HR/personnel records — compensation, discipline, performance evaluation, and personal conflicts — out of this domain.

### Claim revision is supersede-and-replace, not overwrite

Looks like:
If a pending or approved claim is 80% correct, the admin/reviewer could simply edit `claims.summary` and approve it.

Actually:
Claim revision creates a replacement claim, copies the supporting evidence/domain/entity metadata, marks the original claim `superseded`, links `claim_metadata.superseded_by_claim_id`, and writes an append-only `claim_review_events` row with before/after state and reviewer note. Admins can edit approved claims from `/admin/claims`; that edit creates a replacement claim in `pending_review`, so the replacement must be approved before it becomes active Brain/retrieval knowledge.

Why:
The original row is the AI's first interpretation of the evidence. Keeping it makes review quality auditable and gives future AI comparison tools a clean before/after pair to analyze.

Do not change because:
Overwriting claims in place destroys the evidence of what the model got wrong and weakens the provenance chain that makes Oracle answers explainable.

### Non-admin claim review is direct-assignment only for now

Looks like:
`knowledge_domain_review_departments` means department members should see every claim in their mapped domains.

Actually:
The table remains in the schema as a future routing/authorization map, but the current `/claims` page only shows claims that were directly assigned through a `claim_review_question` gap. The old "My review domains" queue is intentionally hidden, and the server action permission check only allows admins or the employee directly assigned to that claim.

Why:
The team wants explicit review sends, including multi-person and review-group assignment, before reopening broad domain queues.

Do not change because:
Re-enabling domain queues can expose large pending-review surfaces to non-admin employees. If domain review is restored later, update `/claims`, `canReviewClaim()`, and this guide together.

### Ineligible models are SELECTABLE (red checkbox), not disabled

Looks like:
Models that don't meet a stage's required capabilities still have an active checkbox in the model-pool grid, just colored red.

Actually:
Admin override is intentional. Sometimes a model is fine for a stage even when one of the canonical capability flags is missing (e.g. OpenRouter hasn't enriched the model yet, but the admin knows it supports tools). Disabling the checkbox would force admins to wait for enrichment or edit settings via SQL.

Why:
The stage-requirements predicates are a heuristic, not ground truth. Red styling + the missing-caps hover tooltip make the override state obvious; no silent risk of accidental selection.

Do not change because:
Disabling the checkbox blocks valid admin overrides and forces SQL editing.

### Stage `thinking` requirement is on Synthesis, not Extraction

Looks like:
The Extraction model card has no reasoning-effort row visible, while Synthesis does — even though extraction is the more "thinking-heavy" task by feel.

Actually:
`thinking` was moved from `STAGE_REQUIREMENTS.extraction` → `STAGE_REQUIREMENTS.synthesis` on 2026-05-28 (`apps/web/lib/stage-requirements.ts`). Extraction benefits more from speed + verbatim quote fidelity; synthesis benefits from extended reasoning when consolidating a large approved-claim corpus into a single Brain section.

Why:
Earlier requirement set forced extraction into reasoning models that produced slower, more elaborate JSON for no provable accuracy win. Moving `thinking` to synthesis matches actual cost/quality observations.

Do not change because:
Putting `thinking` back on extraction excludes Gemini Flash and the cheap GPT-4o-mini path from the extraction pool — both proven good for extraction in our wet-tests.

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

### Quote validation is fuzzy for transcripts, strict for documents

Looks like:
`validateQuote` has an `allowFuzzy` path that accepts a quote when its tokens merely *overlap* the source — contradicting the "deterministic verbatim provenance / no fuzzy match" principle in `docs/oracle/03` and the comment at the top of `quote-validator.ts`.

Actually:
Spoken Teams transcripts are disfluent and the extraction model paraphrases them, so the polished claim quote never appears verbatim in any utterance — strict matching rejected ~every transcript-derived claim. The fuzzy path (opt-in, enabled only on the message/transcript path in `claim-extraction.ts`; documents stay strict) is a **deterministic** token-overlap check (no LLM grader) and anchors the stored evidence to the **real** utterance text, not the model's paraphrase. See `DECISIONS.md` D-transcript-fuzzy-quote.

Why:
Without it the entire Teams-transcript feature produces zero promotable claims. Provenance is preserved as "this real utterance supports this claim" rather than "the model copied these exact words."

Do not change because:
Reverting to strict-only re-breaks transcript extraction. If tightening is wanted, raise `fuzzyMinOverlap` or restrict `allowFuzzy` to transcript-sourced messages — don't remove it.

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

### Uploaded images become knowledge via a two-pass vision→text→extract flow

Looks like:
`document-ingestion` could just send an uploaded image straight to a vision model and ask it for claims. Instead it runs a vision model first to produce a text transcription, then runs the normal extraction model over that text.

Actually:
This is deliberate and load-bearing for provenance. Pass 1 (`transcribeImageToText`) renders the image to faithful text (a structured text topology for diagrams — nodes/edges/swimlane headers, verbatim labels kept inside the nodes). Pass 2 is the unchanged chunk → extract → quote-validate → promote pipeline. Every claim's `exactQuote` is validated against a `document_chunk`, and an image has no text to validate against — so the transcription IS the chunk text, and the verbatim-label rule keeps quotes matchable. The transcription is persisted, so the whole thing stays re-runnable and auditable.

Why:
A single-pass "image → claims" call would force bypassing quote validation, breaking the candidate-before-claim provenance guarantee. Keep the two passes separate.

Do not change because:
Inline image input is implemented only in the Vertex adapter (`toVertexParts` → Gemini `inlineData`); the worker formats the part per provider. The vision route is pinned via the auxiliary registry, not the extraction route, so flipping the extraction model to a non-vision provider does not silently break image ingestion.

### Document extraction quotes must stay inside persisted chunks

Looks like:
The extractor could read a whole uploaded document and return any true statement with a quote from anywhere in the document.

Actually:
`document-ingestion` persists `document_chunks`, formats extraction input as labeled chunk blocks, and expects document-derived candidates to use the exact chunk id as `sourceMessageId`. The promotion executor validates every `exactQuote` against one persisted chunk. Existing uploaded rows keep their old chunks until re-uploaded or deliberately reprocessed with chunk recreation.

Why:
Document claims need quote-level provenance that can be re-run and audited. A quote spanning two chunks, even if semantically correct, cannot be promoted because there is no single chunk evidence row that contains it verbatim.

Do not change because:
Letting document extraction use document-level source ids, paraphrased quotes, or cross-chunk quotes breaks the candidate-before-claim evidence contract and can make valid-looking claims impossible to trace.

Large uploads are processed by `buildDocumentChunkWindows()` in bounded extraction windows. There should be no document-level "first N characters only" cap; each window covers whole persisted chunks and produces its own extraction batch/model run. Reintroducing a silent whole-document cap will make long company docs appear to process successfully while losing most of the knowledge.

### Markdown document quotes normalize formatting, not meaning

Looks like:
A Markdown upload should require the model to reproduce every `**`, table pipe, heading marker, and link exactly.

Actually:
Document quote validation uses `MARKDOWN_DOCUMENT_NORMALIZATION_POLICY` for text/markdown uploads. It deterministically strips or normalizes Markdown syntax such as emphasis markers, heading/list prefixes, inline code ticks, links/images to display text, and table separators before matching. It does not rewrite meaning, do fuzzy matching, or allow cross-chunk quotes.

Why:
Business-process docs commonly contain tables and formatted labels. Models often quote the visible text instead of the raw Markdown punctuation, so strict raw matching rejected true claims even when the source chunk contained the visible statement.

Do not change because:
Documents still need deterministic quote-level provenance. If a new format needs looser matching, add an explicit normalization policy for that format rather than enabling transcript-style fuzzy matching on documents.

### Extraction picker intentionally does not require vision

Looks like:
The Extraction stage handles uploaded-image knowledge, so the model picker should require vision.

Actually:
Images are transcribed by the separate auxiliary Image Vision model before Extraction sees them. `claim-extraction` and the extraction pass inside `document-ingestion` call `OracleAIClient.runObject<ExtractionOutput>()` over text blocks and expect structured JSON. The hard picker requirements for Extraction are therefore structured output plus context window, not image input.

Why:
Requiring vision on Extraction filters out strong text/JSON extraction models for a capability the runtime does not use. The provenance-critical image path remains protected by `default_vision_route`.

Do not change because:
Adding `vision` back to `STAGE_REQUIREMENTS.extraction` in `apps/web/lib/stage-requirements.ts` should only happen if a runtime path starts sending raw image parts directly into the extraction route again. Verify with `document-ingestion.ts` first.

### One brain, but claims render per-reader-language; evidence and Brain never translate

Looks like:
`claim_translations` plus locale-aware retrieval looks like it could fragment into a separate Chinese knowledge graph, or like the whole claim (including its evidence quote) gets translated for China readers.

Actually:
There is exactly ONE knowledge graph. A claim stays canonical in `claims.source_lang` with its verbatim `claim_evidence.exactQuote` intact; `claim_translations` holds display-only summary renderings per language. `searchWithRetrievalPlan(db, plan, locale)` renders `COALESCE(translation, canonical)` for the reader's locale (and `'simple'` tsvector config for `zh-CN`, since Postgres can't tokenize spaceless Chinese). Three deliberate boundaries: (1) **evidence quotes are never translated** — they must stay byte-for-byte for the quote validator; (2) **Brain synthesis is English-only** — `getBrainSectionSnippets` has no locale path; (3) **translation is opt-in per claim** (admin selects claims to send to the China team) and **claim-review questions (`claim_review_question`) are translated per-recipient** so a question is translated to Chinese only when a recipient is a `zh-CN` employee (the verify path reuses main's review-question + review-groups mechanism, not a separate recertification worker).

Why:
Translating evidence would break verbatim provenance; auto-translating every claim or the Brain would burn tokens on knowledge no China employee needs. Per-recipient/opt-in keeps cost proportional to what's actually directed to China while keeping one shared brain. See `china_imp.md`.

Do not change because:
Feeding a translated quote into validation, or adding a locale branch to `getBrainSectionSnippets`, or auto-translating on approval, each reverses a deliberate decision. The locale-rendering SQL fragments live in `buildPlanMetadataFilters()` precisely so the parity guard forces both retrieval branches to stay in lockstep — add new locale logic there, not in one branch.

### The Company Map brain speaks Chinese per employee; quotes and names never translate

Looks like:
A `zh-CN` employee sees Chinese descriptions on the Map and gets Chinese bot replies, so it looks like the system translates content on read — or that a separate Chinese map exists for the Ningbo office.

Actually:
One brain, one map. Chinese lives in three bounded places (plan `plan_chinese_integration.md`, steps 2.1/1.3/1.1): (1) `brain/interview/strings.py` — every Teams-bot string written natively per `public.employees.locale`, with a per-thread pin (`cmap.teams_intake.lang`, migration `013`) when a Chinese opening message arrives from an English-locale employee; (2) the `cmap.translation` sidecar (migration `011`) — write-time companions (`description_en`/`description_zh`, `title_en`/`summary_en`) with English canonical prose kept in the existing columns and zh-CN rows rendered by the Map's `pickText` when the viewer's locale is `zh-CN`; (3) extraction and resolution keep names and quotes verbatim in their source language — `normalize_name` strips full-width punctuation but never rewrites text, cross-lingual identity is alias rows (`cmap.entity_alias.lang`, migration `012`), and Traditional folds to Simplified only inside match keys (`text_util.simplified_fold`). UI chrome stays English; interview questions for zh employees are translated once through the answer seat and cached (`kind='question'`, migration `014`).

Why:
Quotes are evidence and must round-trip byte-for-byte; canonical names stay source-language so the map reflects the documents; native per-locale strings keep operational instructions ("say done" / 「完成」) unambiguous; one brain keeps Chinese and English knowledge as neighbours on the same map.

Do not change because:
Translating a quote breaks the quote validator; machine-rewriting canonical names into English splits identity; folding trad→simp into stored text rewrites evidence; a per-view model call makes the Map slow and non-reproducible; a Chinese map fork fragments the company picture. `china_imp.md` holds the retired claims-system design (principles only — its "Brain synthesis is English-only" line is what this layer replaces).

### The macro/holistic layer runs on its OWN model slot, and Gemini can't serve it

Looks like:
The Admin → Settings Extraction and Vision model pickers should control everything about processing a document, so if extraction is set to Gemini, the whole document pipeline (including the macro/holistic layer) must be using Gemini.

Actually:
The old macro/holistic writer layer — `source-outline`, `macro-relationship-extraction`, `source-coverage-audit`, and document lens fan-out — was deleted in macro-first Stage 3. The `macro` auxiliary slot (`default_macro_route` + `model_pool_macro`) remains reserved for later inferential macro passes; workflow reading uses `workflow_read`, and business-model alignment uses `model_merge`.

Do not change because:
The macro schemas are deep/nested and need a provider-enforced STRICT-json-schema model — and, VERIFIED IN PROD, **Google Gemini 2.5 flash AND pro reject the complex macro/workflow schemas with `400 "the specified schema produces a constraint that is too complex"`** even though Gemini has strict mode for simpler schemas. So the macro primary must be an **OpenAI** strict-json-schema model (`default_macro_route` seeded `openai/gpt-4.1-mini`). Do NOT set strict macro/workflow/model-merge slots to Qwen or DeepSeek (loose `json_object` + Zod validation only), or to Gemini as primary for complex schemas. The fallback pool `model_pool_macro` is load-bearing — both the Qwen and Gemini primaries failed, and only the pool made the layer resilient. Failures are now visible via `job_runs` + `documents.macro_health`; a fresh macro run must leave `documents.macro_health='complete'`.

### The source workflow reader has its OWN model slot and eval log

Looks like:
The workflow reader is just the first extraction step, so the Extraction model picker or the `macro` picker should control it.

Actually:
`source-workflow-read` resolves `workflow_read` (`default_workflow_read_route` + `model_pool_workflow_read`). It is a long-context, flat structured-output pass that writes `source_workflow_maps` before extraction runs. Its Stage 2 evidence is append-only in `evals/macro-first-battery.md`; keep that file current whenever you rerun the gate or BO-2.

Do not change because:
The 2026-07-07 live gate validated the canonical swimlane fixture with `openai/gpt-4.1` and seated it as primary. Gemini 2.5 Pro rejected the workflow schema as too complex. Anthropic Sonnet is still in the pool, and its temperature request-shape is now guarded by `verify:adapter-request-shapes`, but BO-2 must be rerun before promoting it. If `scripts/reevaluate-document.mjs` refuses to wipe the fixture because claims are cited by Brain/gaps, do not force-delete them; run the direct reader gate and record that limitation in the eval log.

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

