---
summary: "Architecture of the Oracle v4 Operational Brain, including web routes, service boundaries, storage, and evidence access."
kind: living
status: current
read-when: changing system design, data flow or how the web app and brain interact
---

# Architecture

The Oracle v4 Operational Brain is tracked in the [greenfield plan](../plan_oracle_greenfield_operational_brain.md#status--read-this-first).

## Components

- Vercel serves the Next.js app and signs employees in through direct Microsoft Entra OIDC.
- Coolify runs `oracle-api` for HTTP requests and `oracle-worker` for background work. Each has a separate Postgres connection pool.
- Dedicated Ashburn Postgres 18.7 stores the operational master spine, evidence ledger, obligations, and typed dependency graph in `ops`. DigitalOcean Spaces stores source files.
- `/map` and `/map/ops` serve the same four operations screens. `/answer`, `/ops/answer`, and the public MCP route use the operational evidence checks. Private message text stays withheld.

The cutover removes the FalkorDB service and the legacy graph builders. The opt-in Stage 8.3 migration drops the retired derived `cmap` GraphRAG tables after a verified backup. Retained source, intake, and withdrawal records stay in Postgres.

Oracle separates its core services and API boundaries according to docs/architecture.md.

Evidence: docs/architecture.md

<!-- kb-decision {"id":"oracle.oracle-components-architecture-oracle-component-boundaries","kind":"incident","scope":"oracle-components-architecture","authority":"application","date":"2026-12-19","status":"settled","source":"docs/architecture.md#components","terms":["oracle components","service boundaries"],"bindings":["docs/architecture.md"],"includes":["Oracle separates its core services and API boundaries according to docs/architecture.md."],"excludes":["Do not bypass canonical sources or modify unrelated scopes."],"exception_to":[],"supersedes":[]} -->

The operational Master Spine writes nodes and events in batches of at most 1,000 distinct records per statement. Each sync keeps all batches in one transaction, and event reconciliation deactivates missing versions only after the complete replacement scope is written.

Evidence: apps/brain/tests/test_ops_master_spine.py

<!-- kb-decision {"id":"oracle.ops-spine-sync-batch-limits-step-4-4-sync-batch-limits","kind":"incident","scope":"ops-spine-sync-batch-limits","authority":"application","date":"2027-01-01","status":"settled","source":"docs/architecture.md#components","terms":["Step 4.4","Master Spine","event reconciliation","batch limits"],"bindings":[],"includes":["The operational Master Spine writes nodes and events in batches of at most 1,000 distinct records per statement. Each sync keeps all batches in one transaction, and event reconciliation deactivates missing versions only after the complete replacement scope is written."],"excludes":[],"exception_to":[],"supersedes":[]} -->

The default map and its operations URL render the same four screens. The answer alias and the operational endpoint use the same employee-scoped handler.

Evidence: apps/brain/brain/api/answer.py

<!-- kb-decision {"id":"oracle.operational-cutover-oracle-operational-route-defaults","kind":"incident","scope":"operational-cutover","authority":"application","date":"2027-01-01","status":"settled","source":"docs/architecture.md#components","terms":["operational brain","answer route","map"],"bindings":[],"includes":["The default map and its operations URL render the same four screens. The answer alias and the operational endpoint use the same employee-scoped handler."],"excludes":[],"exception_to":[],"supersedes":[]} -->

Oracle v4 no longer queues legacy project jobs when a retained source, relationship, or employee access changes. The retained database updates and evidence withdrawal still run.

Evidence: apps/brain/tests/test_chain_debounce.py

<!-- kb-decision {"id":"oracle.retired-graph-rebuild-queue-retired-graph-rebuild-queue","kind":"incident","scope":"retired-graph-rebuild-queue","authority":"application","date":"2027-01-01","status":"settled","source":"docs/architecture.md#components","terms":["operational brain","graph retirement","source withdrawal"],"bindings":[],"includes":["Oracle v4 no longer queues legacy project jobs when a retained source, relationship, or employee access changes. The retained database updates and evidence withdrawal still run."],"excludes":[],"exception_to":[],"supersedes":[]} -->

With the legacy GraphRAG freeze enabled, the glossary drift worker still reads retained passages and known terms but skips the disagreement query backed by retired graph tables.

Evidence: apps/brain/tests/test_ops_post_drop_withdrawal.py

<!-- kb-decision {"id":"oracle.oracle-v4-stage-8-3-glossary-drift-glossary-drift-after-graphrag-retirement","kind":"incident","scope":"oracle-v4-stage-8-3-glossary-drift","authority":"application","date":"2027-01-01","status":"settled","source":"docs/architecture.md#components","terms":["glossary drift","legacy GraphRAG freeze","Stage 8.3"],"bindings":[],"includes":["With the legacy GraphRAG freeze enabled, the glossary drift worker still reads retained passages and known terms but skips the disagreement query backed by retired graph tables."],"excludes":[],"exception_to":[],"supersedes":[]} -->

An unresolved work code keeps corrections, obligations and stage variance scoped to that code. Duration phrases and 3D sampling leave company-wide stage questions eligible for structured answers.

Evidence: apps/brain/tests/test_ops_answer_live_wiring.py

<!-- kb-decision {"id":"oracle.ops-answer-work-code-scope-oracle-work-code-answer-scope","kind":"incident","scope":"ops-answer-work-code-scope","authority":"application","date":"2027-01-01","status":"settled","source":"docs/architecture.md#components","terms":["work code","stage variance","open obligations","corrections"],"bindings":[],"includes":["Company-wide structured answers for unscoped questions with duration phrases."],"excludes":["Corrections, obligations and stage findings from unrelated work when an explicit code cannot be resolved."],"exception_to":[],"supersedes":[]} -->

Directory sync still updates employee and role records after the Stage 8.3 drop. Directory graph seeding and role lifting, and party Person lookup, require an unfrozen legacy graph with both entity tables present. The legacy proactive tick is only scheduled with the freeze off.

Evidence: apps/brain/tests/test_ops_post_drop_withdrawal.py

<!-- kb-decision {"id":"oracle.oracle-v4-stage-8-3-scheduled-sync-scheduled-sync-after-graphrag-retirement","kind":"incident","scope":"oracle-v4-stage-8-3-scheduled-sync","authority":"application","date":"2027-01-01","status":"settled","source":"docs/architecture.md#components","terms":["directory sync","party sync","proactive tick","Stage 8.3"],"bindings":[],"includes":["Directory and party sync remain scheduled when GraphRAG is frozen."],"excludes":["Legacy proactive tick scheduling is skipped when GraphRAG is frozen."],"exception_to":[],"supersedes":[]} -->

## Google Colab GPU batch offload (`#664`)

High-volume `relations` backfills and open-weight/QLoRA evaluations (`plan_colab_gpu_offload.md`) run on ephemeral Google Colab GPU runtimes without placing Colab in any live user or Teams request path:

- **Offline JSONL packets (`apps/brain/brain/colab_packet.py`, `apps/brain/brain/colab_bakeoff.py`, `apps/brain/colab/run_vllm_batch.py`):** exports pending windows and a strict ontology JSON Schema for grammar-constrained vLLM decoding, then re-validates replies on `apps/brain` and scores bake-offs via `brain.intake.bakeoff`.
- **Pull-based leases (`apps/brain/brain/sql/039_colab_leases.sql`, `apps/brain/brain/api/colab.py`, `apps/brain/colab/drain_leases.py`):** when `BRAIN_COLAB_LEASE_ENABLED=true`, workers authenticated with `BRAIN_COLAB_WORKER_TOKEN` claim 15-minute (`<=30m` DB-enforced) chunk leases from `colab_offload=true` sources (excluding live `awaits_reply` interview turns) and submit raw JSON back for server-side `validate_response` and mention embedding. Disabling `BRAIN_COLAB_LEASE_ENABLED` falls back immediately to the standard worker.

GPU-heavy batch offload runs through the documented Colab pipeline described in docs/architecture.md.

Evidence: docs/architecture.md

<!-- kb-decision {"id":"oracle.oracle-colab-gpu-offload-google-colab-gpu-batch-offload-664","kind":"incident","scope":"oracle-colab-gpu-offload","authority":"application","date":"2026-12-19","status":"settled","source":"docs/architecture.md#google-colab-gpu-batch-offload-664","terms":["Colab GPU offload","batch offload"],"bindings":["docs/architecture.md"],"includes":["GPU-heavy batch offload runs through the documented Colab pipeline described in docs/architecture.md."],"excludes":["Excludes Oracle employee-facing operations and employee knowledge product."],"exception_to":[],"supersedes":[]} -->

## Project-manager message intake (`#607`)

Teams chat (`apps/brain/brain/intake/graph_chats.py`), ClickUp (`apps/brain/brain/intake/clickup.py`), and authorized Exchange mail (`apps/brain/brain/intake/graph_mail.py`) collect into `cmap.intake_item` and `cmap.intake_thread`, apply drop-only cleaning (`apps/brain/brain/intake/clean.py`), and ingest kept threads as `transcript` sources with `origin IS NOT NULL` (`apps/brain/brain/intake/ingest.py`, gated by `BRAIN_INTAKE_ENABLED` and `BRAIN_INTAKE_MAX_USD`):

- **Three-pass `relations_messages` & OpenAI native batch (`apps/brain/brain/extract/relations.py`, `apps/brain/brain/llm_batch.py`):** message sources (`origin IS NOT NULL` when `relations_messages` is seated) group turns into intact `<=12,000`-character windows (`<=8,000` characters on mega-threads) and execute Pass 1 (`relations_messages.md`), Pass 2 (`relations_messages_audit.md`), and Pass 3 (`relations_messages_gate.md`, `<=25` relations per item) as three `/v1/responses` batch rounds on `https://api.openai.com/v1/batches` (`<=30m` bounded polling, strict `custom_id` reconciliation, automatic temporary file deletion, and automatic synchronous OpenRouter fallback when `OPENAI_API_KEY` / `BRAIN_OPENAI_API_KEY` is unset).
- **Message business-function sorting (`apps/brain/brain/function_assign.py`):** routes `origin IS NOT NULL` passages to `BRAIN_MESSAGE_FUNCTION_MODEL` or `relations_messages` (`openai/gpt-6-luna`, never a frontier model) by default.

Project-manager message intake follows the architecture contract documented in docs/architecture.md.

Evidence: docs/architecture.md

<!-- kb-decision {"id":"oracle.oracle-pm-message-intake-project-manager-message-intake-607","kind":"incident","scope":"oracle-pm-message-intake","authority":"application","date":"2026-12-19","status":"settled","source":"docs/architecture.md#project-manager-message-intake-607","terms":["project manager message intake"],"bindings":["docs/architecture.md"],"includes":["Project-manager message intake follows the architecture contract documented in docs/architecture.md."],"excludes":["Excludes Oracle employee-facing operations and employee knowledge product."],"exception_to":[],"supersedes":[]} -->

ClickUp's API returns the private flag on spaces only, never on folders or lists, so folders and lists inherit their space's permission and a list missing from the listing is quarantined.

Evidence: apps/brain/brain/intake/clickup_docs.py

<!-- kb-decision {"id":"oracle.clickup-permission-inheritance-clickup-permission-inheritance","kind":"incident","scope":"clickup-permission-inheritance","authority":"application","date":"2026-12-24","status":"settled","source":"docs/architecture.md#project-manager-message-intake-607","terms":["ClickUp private flag","ClickUp list permission","folder and list inherit space"],"bindings":[],"includes":["ClickUp's API returns the private flag on spaces only, never on folders or lists, so folders and lists inherit their space's permission and a list missing from the listing is quarantined."],"excludes":[],"exception_to":[],"supersedes":[]} -->

In the local Stage 8.3 rehearsal, the retained mail reader indexes passages after the derived GraphRAG tables are dropped. Evidence stays usable while another mailbox copy survives. Withdrawal of the last copy retracts the indexed source and blocks the in-flight result before it publishes new support.

Evidence: apps/brain/tests/test_ops_post_drop_withdrawal.py

<!-- kb-decision {"id":"oracle.ops-post-drop-mail-stage-8-3-local-mail-rehearsal","kind":"incident","scope":"ops-post-drop-mail","authority":"application","date":"2027-01-01","status":"settled","source":"docs/architecture.md#project-manager-message-intake-607","terms":["Stage 8.3","post-drop mail indexing","last-copy withdrawal"],"bindings":[],"includes":["Evidence with a surviving mailbox copy remains available for reasoning."],"excludes":["Evidence whose last mailbox copy was withdrawn cannot support new output."],"exception_to":[],"supersedes":[]} -->

## Teams live meetings (Recall.ai)

An admin (`POST /api/teams/live/start`) or a Teams user (`@The Oracle join
<meeting link>`) creates a Recall.ai bot for the meeting. Recall posts signed
events to `/api/teams/live/recall`; the route verifies the signature, returns
202, and when Recall reports a finished transcript (`transcript.done` or
`bot.done`) records the final transcript in the brain as a `transcript` source.

Teams live meeting recording uses the Recall.ai integration authorized for Oracle.

Evidence: docs/architecture.md

<!-- kb-decision {"id":"oracle.oracle-teams-live-meetings-teams-live-meetings-recall-ai","kind":"incident","scope":"oracle-teams-live-meetings","authority":"application","date":"2026-12-19","status":"settled","source":"docs/architecture.md#teams-live-meetings-recallai","terms":["Teams live meetings","Recall.ai"],"bindings":["docs/architecture.md"],"includes":["Teams live meeting recording uses the Recall.ai integration authorized for Oracle."],"excludes":["Excludes Oracle employee-facing operations and employee knowledge product."],"exception_to":[],"supersedes":[]} -->

## Teams-native command wrapper

The Recall listener itself cannot be invited from the Teams people picker as an internal employee. To let employees initiate it from Teams, The Oracle also exposes a Bot Framework endpoint:

```
Teams user adds The Oracle app to a meeting/chat
  ↓
@The Oracle join <Teams meeting link>
  ↓
Azure Bot Service -> /api/teams/bot/messages
  • verifies Bot Framework auth via MICROSOFT_BOT_APP_ID/PASSWORD
  • strips the @mention and parses join/listen/start commands
  • refuses anyone the brain does not confirm as an active employee
  • uses Teams meeting context for joinUrl when available
  • otherwise asks the user to include the meeting link
  • creates the Recall live bot
```

So the user-facing flow originates inside Teams, while the live audio/STT work is still performed by Recall.

Current production wiring (2026-06-09): Azure Bot resource `theoracle-popcre-teams-bot` routes the Microsoft Teams channel to `https://oracle.designflow.app/api/teams/bot/messages`; the Teams organization app `The Oracle` is uploaded with app id `17ccd7a1-b90b-428c-9966-33e7fb832923`. This does not replace Recall.ai for live audio/STT; it only provides the native Teams command surface.

Teams interactions route through the Teams-native command wrapper documented in docs/architecture.md.

Evidence: docs/architecture.md

<!-- kb-decision {"id":"oracle.oracle-teams-command-wrapper-oracle-teams-native-command-wrapper","kind":"incident","scope":"oracle-teams-command-wrapper","authority":"application","date":"2026-12-19","status":"settled","source":"docs/architecture.md#teams-native-command-wrapper","terms":["teams command wrapper","oracle teams"],"bindings":["docs/architecture.md"],"includes":["Teams interactions route through the Teams-native command wrapper documented in docs/architecture.md."],"excludes":["Do not bypass canonical sources or modify unrelated scopes."],"exception_to":[],"supersedes":[]} -->

## Identity model

One human → one `employees` row → many `employee_identities` rows.

- `employees.email` is the **primary contact** for the human (used for display, admin contact, and first-login bootstrap).
- `employee_identities` is the authoritative source for `(auth_provider, auth_user_id)`. Microsoft Entra OIDC identifies the user. The linker maps the Entra identity to the employee row through this table.
- The linker resolves a session by `(auth_provider, auth_user_id)` first. On miss it bootstraps by matching the verified provider email against `employees.email` OR any existing `employee_identities.email` row, then creates a new identity. See `packages/auth/src/link.ts`.
- The RLS helper `current_employee_id()` joins `employees` with `employee_identities` on `auth.uid()` — RLS does not read `employees.auth_user_id` directly.
- `employee_identities` is the only identity source in the current schema and production database. Rerun-safe raw migration `98_drop_deprecated_employee_identity_columns.sql` removed the old `employees.auth_user_id`, `employees.auth_provider`, and `employees.auth_provider_subject` fields in release `30eed14` on 2026-07-29. A second full migration run and protected post-drop login both passed. The verifier supports both the all-present pre-drop state and the all-absent post-drop state, and fails loudly on partial state. See `DECISIONS.md` D2.multi-identity.
- `employees.departments text[]` (multi-value, authoritative) replaces `employees.department varchar` (single-value, nullable, deprecated). All new code reads `departments`; legacy code falls back to `department`.
- Employee removal is a soft-disable: Admin -> Employees writes `employees.disabled_at` through `updateEmployeeAccess()`. Disabled employees cannot link or continue sessions (`packages/auth/src/link.ts`, `apps/web/lib/auth-guard.ts`, and RLS helpers check `disabled_at IS NULL`), but historical references remain intact. Do not hard-delete employees from the GUI without a separate archival/reference-cleanup design.

Oracle enforces the identity model documented in docs/architecture.md across Brain and service paths.

Evidence: docs/architecture.md

<!-- kb-decision {"id":"oracle.oracle-identity-model-identity-model","kind":"incident","scope":"oracle-identity-model","authority":"application","date":"2026-12-19","status":"settled","source":"docs/architecture.md#identity-model","terms":["Oracle identity model"],"bindings":["docs/architecture.md"],"includes":["Oracle enforces the identity model documented in docs/architecture.md across Brain and service paths."],"excludes":["Excludes Oracle employee-facing operations and employee knowledge product."],"exception_to":[],"supersedes":[]} -->

<!-- kb-decision {"id":"oracle.derived-text-visibility-visibility-of-text-derived-from-documents","kind":"incident","scope":"derived-text-visibility","authority":"application","date":"2026-12-24","status":"superseded","source":"docs/architecture.md#identity-model","terms":["document access","disagreements","open questions","source_ids"],"bindings":[],"includes":["Text the brain derives from documents is shown only to a reader who may read every document it came from. A disagreement needs both of its sides readable, checked with source_visible_sql; a stored question is checked through cmap.open_question.source_ids with question_shown_sql. With no signed-in reader only workspace-visible documents count. Questions written from whole department reports carry no document list, so this check cannot cover them."],"excludes":[],"exception_to":[],"supersedes":[]} -->

Text derived from documents is shown only to a reader who may read every document it came from: source_visible_sql for both sides of a disagreement, question_shown_sql for stored questions, card_shown_sql for recommendations. With no signed-in reader only workspace documents count. An empty source_ids means not known and hides the text from everyone. A question from a report keeps the documents its findings name and its prompt showed, not every member's.

Evidence: apps/brain/brain/sql/136_report_question_sources.sql

<!-- kb-decision {"id":"oracle.derived-text-visibility-who-may-see-text-derived-from-documents","kind":"incident","scope":"derived-text-visibility","authority":"application","date":"2026-12-25","status":"settled","source":"docs/architecture.md#identity-model","terms":["document access","disagreements","open questions","recommendations","source_ids"],"bindings":[],"includes":["Text derived from documents is shown only to a reader who may read every document it came from: source_visible_sql for both sides of a disagreement, question_shown_sql for stored questions, card_shown_sql for recommendations. With no signed-in reader only workspace documents count. An empty source_ids means not known and hides the text from everyone. A question from a report keeps the documents its findings name and its prompt showed, not every member's."],"excludes":[],"exception_to":[],"supersedes":["oracle.derived-text-visibility-visibility-of-text-derived-from-documents"]} -->

Every table in the cmap schema declares in apps/brain/brain/source_text.py how it forgets a document that closes (is withdrawn, or no longer open to everyone): checked at read time, cleared on withdrawal, swept by a job, or free of document text, with the function that does it. A new table without an entry fails tests/test_source_text_register.py. A process flow keeps no words of such a document: forget_flow_words removes them.

Evidence: apps/brain/brain/source_text.py

<!-- kb-decision {"id":"oracle.source-text-register-how-a-brain-table-forgets-a-document","kind":"incident","scope":"source-text-register","authority":"application","date":"2026-12-25","status":"settled","source":"docs/architecture.md#identity-model","terms":["new cmap table","source text register","withdrawn document"],"bindings":[],"includes":["Every table in the cmap schema declares in apps/brain/brain/source_text.py how it forgets a document that closes (is withdrawn, or no longer open to everyone): checked at read time, cleared on withdrawal, swept by a job, or free of document text, with the function that does it. A new table without an entry fails tests/test_source_text_register.py. A process flow keeps no words of such a document: forget_flow_words removes them."],"excludes":[],"exception_to":[],"supersedes":[]} -->
