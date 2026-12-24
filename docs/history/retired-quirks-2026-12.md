---
summary: "Warnings about the claims system removed in #398 (2026-11-04), moved word for word from the intentional quirks guide. None of it describes code that exists today."
kind: archive
status: done
read-when: "tracing why the removed claims system, its model routing or its taxonomy worked as they did"
---

# Retired quirks, December 2026

This text describes the system removed in #398 (2026-11-04). Nothing here applies to the current code. The sections were moved word for word from [the intentional quirks guide](../agents/11-intentional-quirks.md) under [issue #2109](https://github.com/u2giants/theoracle/issues/2109), which records the evidence for each one. For how the system works now, read that guide.

## The removed claims system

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

### Quote validation is fuzzy for transcripts, strict for documents

Looks like:
`validateQuote` has an `allowFuzzy` path that accepts a quote when its tokens merely *overlap* the source — contradicting the "deterministic verbatim provenance / no fuzzy match" principle in `docs/oracle/03` and the comment at the top of `quote-validator.ts`.

Actually:
Spoken Teams transcripts are disfluent and the extraction model paraphrases them, so the polished claim quote never appears verbatim in any utterance — strict matching rejected ~every transcript-derived claim. The fuzzy path (opt-in, enabled only on the message/transcript path in `claim-extraction.ts`; documents stay strict) is a **deterministic** token-overlap check (no LLM grader) and anchors the stored evidence to the **real** utterance text, not the model's paraphrase. See `DECISIONS.md` D-transcript-fuzzy-quote.

Why:
Without it the entire Teams-transcript feature produces zero promotable claims. Provenance is preserved as "this real utterance supports this claim" rather than "the model copied these exact words."

Do not change because:
Reverting to strict-only re-breaks transcript extraction. If tightening is wanted, raise `fuzzyMinOverlap` or restrict `allowFuzzy` to transcript-sourced messages — don't remove it.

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

