---
summary: "AGENTS.md section 3: full table of which documents to read, and which to skip, for each kind of task."
kind: living
status: current
read-when: deciding which document to open for a task
---

<!-- Moved verbatim from AGENTS.md (issue #22). AGENTS.md is the router. -->

## 3. Documentation map: what to read for each task

Oracle 2 and the old workers were removed in #398 (2026-11-04); rows that pointed at the deleted code were removed.

Always start with:

- `AGENTS.md`

Then load additional docs only when relevant — do not bulk-read every `.md` file.

| Task / question | Read these docs | Usually do not need |
|---|---|---|
| Greenfield Operational Brain (Oracle v4), dedicated Ashburn Postgres server, DigitalOcean Spaces / direct Microsoft SSO cutover, freezing legacy GraphRAG, `ops` schema, obligation folding, typed SQL property graph with schedule slack, or retiring FalkorDB & derived `cmap` tables | [plan_oracle_greenfield_operational_brain.md](../../plan_oracle_greenfield_operational_brain.md) (read STATUS table first — do not re-derive or re-plan; parent #3324, stages #3325–#3332), `oracle_brain_broken.md`, [plan_oracle_follow_the_work_trial.md](../../plan_oracle_follow_the_work_trial.md) (#3109), registered handoff `HANDOFF.d/2026-12-31T2228Z-edge-dev-antigravity-greenfield-operational-brain-plan.md` | Legacy `cmap` GraphRAG expansion plans |
| Bake-off test data and results | `evals/bakeoffs/`. Keep reproducible public-safe inputs, answer keys, per-input scores, and the decision together. Link the results from the owning issue and keep real company inputs and raw responses in approved private storage. | Raw private inputs or outputs |
| Company Map (v3 program) model stages / model bake-off / model page / which model for which stage | [plan_oracle_company_map.md](../../plan_oracle_company_map.md) (STATUS first; parent #240), [docs/company-map/model-stage-job-brief.md](../company-map/model-stage-job-brief.md) (per-stage role briefs, bake-off protocol, model-page spec), `apps/brain/brain/config.py` and the stage call sites it names | Legacy admin model-pool internals; old provider-adapter docs |
| Trial of an Oracle that follows pieces of work instead of names | [plan_oracle_follow_the_work_trial.md](../../plan_oracle_follow_the_work_trial.md) (STATUS first; #3109), `oracle_brain_broken.md` | The Company Map build steps |
| Slow document classification blocking releases | [Resumable passage classification](../../plan_oracle_flat_classification_drain.md) (STATUS first; #768) | Provider bake-offs and unrelated queue backlogs |
| Chinese (Mandarin) integration: language detection, CJK-safe reading, bilingual map content, Chinese bot/answers/interviews, zh eval | [plan_chinese_integration.md](../../plan_chinese_integration.md) (STATUS table first — do not re-derive or re-plan) | `china_imp.md` (retired claims-system design — principles only), GAP-4 rows in `plan_deferred_product_and_infrastructure_gaps.md` |
| Meeting-transcript triage pipeline: Graph enumeration, ScaleDown triage + summaries, `/map/meetings` review list, approved fluff-stripped ingest, Recall routing | [plan_meeting_triage_pipeline.md](../../plan_meeting_triage_pipeline.md) (STATUS table first — do not re-derive or re-plan) | Old-system Recall/Trigger notes in DECISIONS.md; the interview/Teams-chat intake path (unchanged) |
| ClickUp content coverage, history recovery and employee answer proof | [ClickUp content recovery plan](../../plan_clickup_content_recovery.md), STATUS first | Unrelated message sources |
| Project-manager message intake: ClickUp, Teams chat, and authorized email collection, drop-only cleaning, `relations_messages` multi-pass extraction, OpenAI native batching, or `#607` model/ScaleDown qualification | [plan_pm_message_intake.md](../../plan_pm_message_intake.md) (STATUS table first — do not re-derive or re-plan; issue #607), [evals/bakeoffs/pm-intake-2026-11/2026-11-22-pm-intake-luna-v7-qualification.md](../../evals/bakeoffs/pm-intake-2026-11/2026-11-22-pm-intake-luna-v7-qualification.md), [evals/bakeoffs/pm-intake-2026-11/2026-11-22-pm-intake-step-2-4-and-2-5-proof.md](../../evals/bakeoffs/pm-intake-2026-11/2026-11-22-pm-intake-step-2-4-and-2-5-proof.md), [docs/verification/2026-11-22-pm-intake-pilot-and-colab-drain-proof.md](../verification/2026-11-22-pm-intake-pilot-and-colab-drain-proof.md), [docs/verification/2026-11-23-pm-and-licensing-step41-proof.md](../verification/2026-11-23-pm-and-licensing-step41-proof.md) | Retired claims-system specs; day-to-day web UI docs |
| Google Colab GPU batch offload, open-weight vLLM bake-offs, QLoRA fine-tuning, or `/colab/*` pull leases | [plan_colab_gpu_offload.md](../../plan_colab_gpu_offload.md) (STATUS table first — do not re-derive or re-plan; issue #664), verification proofs ([open-weight bake-off](../../evals/bakeoffs/pm-intake-2026-11/2026-11-colab-openweight-tuning.md), [QLoRA qualification](../../evals/bakeoffs/pm-intake-2026-11/2026-11-colab-relations-qualification.md), [sandbox drain](../verification/2026-11-colab-sandbox-drain-proof.md), [production drain](../verification/2026-11-22-pm-intake-pilot-and-colab-drain-proof.md)), [plan_pm_message_intake.md](../../plan_pm_message_intake.md) for `#607` Step 2.3 gates | Legacy provider-adapter docs; day-to-day web UI docs |
| Quick repo orientation | `README.md`, `AGENTS.md` | Deep docs under `docs/` unless task requires them |
| Modify app behavior or project-owned code | `AGENTS.md`, relevant folder-level `README.md` if present, `docs/architecture.md` if system design is affected | `docs/deployment.md` unless deploy behavior changes |
| Add or change configuration, env vars, feature flags, secrets | `AGENTS.md` §12, `docs/configuration.md`, `docs/deployment.md` if prod/runtime env is affected | Unrelated architecture docs |
| Pull secrets from 1Password via the MCP server or `op` CLI | `AGENTS.md`, `docs/1password.md` | Unrelated architecture docs |
| Change local setup, dev scripts, test/lint/debug workflow, package scripts, or tooling | `AGENTS.md`, `docs/development.md`, relevant package/config files | `docs/deployment.md` unless CI/CD changes |
| Change task classification or its Phase 3 pilot | `AGENTS.md`, `docs/verification/phase-3-task-gates-pilot.md`, `.ai-devops/task-gates.json`, `scripts/test-task-gates.sh` | Product, model, and production docs |
| Change database schema, migrations, models, external IDs, or data flow | `AGENTS.md`, `docs/architecture.md`, `docs/configuration.md` if env/config is affected, `packages/db/src/schema.ts`, relevant migration/model docs | Deployment docs unless rollout/deploy behavior changes |
| Change Teams transcript ingestion (Graph path) | `AGENTS.md` §7 + §11 quirks, `docs/architecture.md` §"Teams transcript ingestion" | Recall docs unless both paths are affected |
| Change Recall.ai live bot path | `AGENTS.md` §7 + §11 quirks, `docs/architecture.md` §"Teams live participation (Recall.ai)" | Microsoft Graph Teams ingestion docs |
| Investigate a bug or incident | `AGENTS.md` §14 (critical incidents), docs for the affected area, `HANDOFF.md` if present | Unrelated folder-level READMEs |
| Continue unfinished work | `AGENTS.md`, `HANDOFF.md`, docs named inside `HANDOFF.md` | Unrelated plans |
| Work in a subfolder with its own README | `AGENTS.md`, that folder-level `README.md`, and only broader docs referenced there | Other folder-level READMEs |
| Claude Code session | `CLAUDE.md`, then `AGENTS.md` | Other docs unless task requires them |
| Documentation-only cleanup | `AGENTS.md`, `README.md`, [`docs/INDEX.md`](../INDEX.md) (generated; find documents here first), affected docs under `docs/`, folder-level READMEs only where relevant, `HANDOFF.md` if present; finish with `ai-doc-health --repo .` clean | Source files except as needed to verify accuracy |
| Known runtime failure, stale verification code, migration drift, missing production proof, or release automation | `plan_repo_reliability_and_release_gaps.md` (read its STATUS table first), `AGENT_ERROR_LOG.md`, affected code, `docs/deployment.md` when release behavior changes | Historical handoff blocks except for evidence |
| Deferred product or infrastructure gap: taxonomy apply, entity-aware retrieval, China review/search, attachment cache, Vertex GCS, eval UI, provider batch, secret rotation, identity cleanup | `plan_deferred_product_and_infrastructure_gaps.md` (read its STATUS table first), the affected topic doc and source files | Macro-first supporting history unless the gap changes macro evidence or serving |
| Fix an Oracle quality defect or build a consultant feature: answer accuracy, data domains/business functions, source dates and versions, contradictions, relationships and ordered flows, gap finding and interviews, corrections, Teams Q&A, briefings, operational numbers | `plan_oracle_repair_and_consultant_upgrade.md` (read its STATUS table first), `docs/audit-2026-11-11-oracle-goals.md`, the affected `apps/brain/brain` files | Legacy `packages/*` claim code |
| Repair mail processing, item-to-receipt evidence and independent evaluation | [Evidence refactor STATUS](../../plan_oracle_evidence_refactor.md), [advice and exception scoring](../decisions/2026-12-12-oracle-advice-and-exceptions.md) | Retired claims code |
| Continuous messy-stream connectors (email/Teams/ClickUp), structured CSV/ClickUp-to-graph mapping + OCEL 2.0 event log, Person-to-Role lifting, concept authority rules, decision precedents, hybrid lexical+vector search + global thematic synthesis & `recall@budget`, Company Constitution/glossary/lenses, read-only MCP server, opt-in proactive loops, or conditional process reality/conformance | [plan_context_layer_and_messy_stream_brain.md](../../plan_context_layer_and_messy_stream_brain.md) (read STATUS first — do not re-derive or re-plan; issue #768), [ClickUp activity verification](../verification/2026-12-04-clickup-activity-import-verification.md), [ClickUp read and path proof](../verification/2026-12-07-clickup-read-and-path-proof.md), registered handoff `HANDOFF.d/2026-12-01T2109Z-edge-dev-antigravity-context-layer-messy-stream-plan.md` | Legacy `packages/*` claim code; `#520`-owned rows in `plan_oracle_repair_and_consultant_upgrade.md` |
| Implement the database advisor recommendations | [Database advisor plan](../../plan_oracle_database_advisor.md), STATUS first | Unrelated advisor cleanup |

Rules:
- MUST be task-based.
- MUST NOT become a flat list of every Markdown file.
- Read `HANDOFF.md` whenever it exists. It is a static pointer: the real handoffs are the files in `HANDOFF.d/`. Read them newest-first and follow the retention rules in §3a.
- Update this documentation map when documentation files are added, removed, renamed, or repurposed.
