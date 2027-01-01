# AGENTS.md — The Oracle Developer Guide

The complete document index is [`docs/INDEX.md`](docs/INDEX.md), generated from document headers. Search it for your topic's keywords (or read it) before opening or searching any other document. Open a document only when its summary matches your task.

Read this first. It is the canonical operating guide for developers and AI coding sessions working in `u2giants/theoracle`. This file is a router: detail lives in `docs/` and is found through the index.

Every new Markdown file opens with the four-key header (`summary`, `kind`, `status`, `read-when`); then regenerate the index with `ai-doc-health --repo . --fix-index` (never hand-edit `docs/INDEX.md`). Rules: `.doc-health.json`, and `docs/doc-health.md` in `popcre/ai-devops`.

**Ask staff only in a shared group chat (owner rule, 2026-12-22).** An AI never messages a staff member privately. It asks in the Teams group with that person, Albert and Albert's Claude, named `<Name>+Claude+Albert`. This grants no permission to send. **Exception (owner, 2026-12-24):** Oracle's own interview bot may ask people one to one; it stays off until the accuracy work is complete. [Full rule](https://github.com/popcre/shared-db/blob/main/docs/business-rules/company-operations-and-systems-of-record.md#ops-10-ai-asks-staff-only-in-a-shared-group-chat).

## 0. Core intent — read before anything else (owner, 2026-12-17)

Albert has had to repeat this too often. It outranks any plan step or metric below it.

**What the system must do:** understand the company the way a sharp long-time colleague would, and leave people as little work as possible. **We build it the same way.** Albert's words: "I want to give as little work to humans as possible"; "to minimize work for humans you need to *understand* what's going on in the email, not just rigidly try to make rules to process the emails."

**The finished system** (owner answers, 2026-12-17; exact words in [`docs/owner-rulings.md`](docs/owner-rulings.md)):

- Sees the whole company, which no person can hold in their head, and forms its own view of the best way to run each business function. "Best" means faster to the customer and fewer costly mistakes.
- Answers like a veteran, spots trouble early, and advises the owner.
- Finds patterns by itself and proposes the change with the reason. His example: 3D sampling is budgeted 15 days but averages 21, so suggest changing the stage, and why.
- Judges whose job a question is by what the question needs, not by who sent or received it. When people keep asking the wrong person, it answers them and also shows what to fix so they stop needing to ask.
- Tells the person who can fix a problem, their manager and the owner at the same time. When unsure, it asks the people involved.

Test every piece of work against these, and say in the plan or PR how it passes:

1. **Understand before processing.** For any message: who is asking, and why does their job need this? Whom are they asking, and why would that person know or decide? What is waiting on the answer? A label (department, category, tier) without that reasoning is not understanding.
2. **Fix the root, not the instance.** A wrong answer is a symptom. Find what the system failed to understand and correct it there, so every similar case comes out right.
3. **Learn from every human touch.** When a person corrects the system, learn *why*: infer it from evidence first and let them confirm in a word; ask only if it cannot be inferred. The reason must change the system's understanding, not sit in a log.
4. **Spend human time last.** Use the mail, chats, tasks and records already here before asking anyone. Never hand people a list to sort. Ask only what settles many future cases, and bring your best guess.
5. **Step back.** Name the larger purpose a small task serves. If it serves none, stop and say so. If the purpose is unclear, ask Albert: he invites big-picture questions, not detail questions.

**Oracle's core faults are collected in [oracle_brain_broken.md](oracle_brain_broken.md) (owner, 2026-12-30).** Read it before you repair or extend the brain, and add every core fault of design, structure or logic you find; its top says how.

**Greenfield Operational Brain & dedicated Ashburn Postgres (2026-12-31, #3324):** read [plan_oracle_greenfield_operational_brain.md](plan_oracle_greenfield_operational_brain.md) STATUS first; do not re-derive or re-plan. Owns Stages 1–8 (#3325–#3332): freezing legacy GraphRAG, dedicated 16 GB Ashburn Postgres + DigitalOcean Spaces + direct Microsoft SSO, hard-walled `ops` schema, POP master spine, open/closed stage expectations, obligation folding, typed bitemporal SQL property graph with schedule slack, and FalkorDB/`cmap` retirement.

**Live prompt, thinking-truncation, and routing bug fixes (2027-01-01):** read [plan_oracle_v4_live_prompt_and_routing_bugs.md](plan_oracle_v4_live_prompt_and_routing_bugs.md) STATUS first; do not re-derive or re-plan. Owns fixing the five live bugs uncovered by the 2027-01-01 swarm bake-off (`ops_answer`, `ops_extract`, `ops_blind_verify`, `ops_embed`, `interview_clarify`).

## 1. Project summary

The Oracle is the Company Map for POP Creations / Spruce Line. It reads company source documents and meeting transcripts into a map of how the business works, answers employee questions from that map, and interviews employees over Teams to fill gaps. Moving parts: the Next.js web app on Vercel (`apps/web`), the Python brain service on Coolify (`apps/brain`), and Supabase for database, auth and storage. The outcome that matters is explainable business knowledge: every fact keeps a verbatim quote and its source. The older claims system, Trigger.dev workers and Oracle 2 were removed in #398 (2026-11-04).

## 2. AI tool notes

Claude Code uses .claudeignore. Other tools follow **What to ignore** in this file. Do not bulk-load historical specs or generated SQL.

## Consultant overhaul discovery

**Working first, security and retention second (Albert, 2027-01-01 2:39 PM EST, temporarily superseding 2026-12-23 provider retention):** "i don't care about privacy or data retention or anything like that right now. i have been working on The Oracle for 11 months now (you'll notice we are on v4 now. that's 4 full rebuilds) and have not gotten it working. we are going to first get it 100% working, and then figure out how to secure it." Do not let provider data-retention limits (`zdr`, `data_collection: deny`, `store: false`) or privacy restrictions block functionality, accuracy, prompt/context caching, session persistence, or model tests while getting Oracle v4 100% working; revisit security and retention once it works. Full ruling: [`docs/owner-rulings.md`](docs/owner-rulings.md).

**Provider retention (Albert, 2026-12-23, paused by 2027-01-01 ruling above):** Stop OpenRouter hosts from retaining text "if it doesn't restrict us from using any models or slow us down or reduce accuracy/functionality". The shared provider rules (`apps/brain/brain/provider_registry.py`) ask for no-retention hosts whenever a model has one; a model without one is still allowed. Never set it account-wide: the embedding model has no such host. Independent contractual obligations still apply.

**Quality before price — standing owner rule (Albert, 2026-12-08 3:21 PM EST):** "Don't use anything just because it's cheaper, if it's not of at least the same or higher quality output. not now, and not after Sunday." Never pick a model, provider or tool for lower cost unless a blind test on real inputs shows its output at least as good as the current one.

**Oracle evidence refactor (#768).** Read [the evidence refactor STATUS](plan_oracle_evidence_refactor.md) first for reliable mail processing, order tracing, business evaluation and model trials. Do not re-plan.

**Current program (2026-10-27):** read [plan_oracle_company_map.md](plan_oracle_company_map.md) STATUS first; older plans were removed in #398.

**Repair and consultant-grade upgrade (2026-11-11):** read [plan_oracle_repair_and_consultant_upgrade.md](plan_oracle_repair_and_consultant_upgrade.md) STATUS first; do not re-derive or re-plan. It owns every defect in [`docs/audit-2026-11-11-oracle-goals.md`](docs/audit-2026-11-11-oracle-goals.md) (answer quality, data domains, dates, relationships, interviews, corrections, consultant features).


**Chinese (Mandarin) integration (2026-11-08):** read [plan_chinese_integration.md](plan_chinese_integration.md) STATUS first; do not re-derive or re-plan. `china_imp.md` is prior art for the retired claims system.

**Interview bot conversation rebuild (2026-11-18):** read [plan_interview_conversation_rebuild.md](plan_interview_conversation_rebuild.md) STATUS first; do not re-derive or re-plan (issue #604).

**Meeting-transcript triage pipeline (2026-11-08):** read [plan_meeting_triage_pipeline.md](plan_meeting_triage_pipeline.md) STATUS first; do not re-derive or re-plan. Meeting corpus growth lives here (the document corpus is complete per the owner).

**ClickUp Docs, attachments, fields and history recovery:** Read [the implementation plan](plan_clickup_content_recovery.md) STATUS first for issue #768.

**Large documents blocking Brain releases:** Read the [resumable passage classification plan](plan_oracle_flat_classification_drain.md) STATUS first (#768).

**Project-manager message intake (2026-11-18):** read [plan_pm_message_intake.md](plan_pm_message_intake.md) STATUS first; do not re-derive or re-plan. Teams chat, ClickUp and (blocked) email intake at lowest passing cost; issue #607.

**Google Colab GPU batch offload and fine-tuning (2026-11-21):** read [plan_colab_gpu_offload.md](plan_colab_gpu_offload.md) STATUS first; do not re-derive or re-plan. Offloads bulk relations extraction, open-weight vLLM bake-offs, and QLoRA tuning onto prepaid Colab Compute Units via pull leases; issue #664.

**Context layer & messy-stream company brain upgrades (2026-12-01):** read [plan_context_layer_and_messy_stream_brain.md](plan_context_layer_and_messy_stream_brain.md) STATUS first; do not re-derive or re-plan. Continuous messy-stream connectors, structured mapping + OCEL 2.0 event log, Person-to-Role lifting, authority rules, decision precedents, hybrid lexical+vector retrieval + global thematic synthesis, constitution/glossary/lenses, read-only MCP, opt-in proactive loops, and conditional process reality/conformance (zero hand-kept wiki); issue #768.

Production database scripts never use the session pooler (port 5432; the brain owns it): read via the Supabase MCP, write via transaction mode (port 6543). See [§12](docs/agents/12-credentials-and-environment.md).

Database advisor implementation: read [the plan STATUS](plan_oracle_database_advisor.md) for employee search, source cleanup, embedding writes and trigger hardening (#1072).

## 3. Task router — where each section now lives

`AGENTS.md` is kept small because it loads into every AI session. The full text of
sections §3, §4, §7–§9 and §11–§15 moved **verbatim** (same headings and numbers)
into `docs/agents/`. Every rule there still binds exactly as before; any reference
to "AGENTS.md §N" means the file below. Read only the file(s) your task needs.

| Section | File | Read it when |
|---|---|---|
| §3 Documentation map (full task → docs table and its rules) | [`docs/agents/03-documentation-map.md`](docs/agents/03-documentation-map.md) | Choosing which topic doc, plan, or handoff to read for a task; adding, removing, or renaming docs (the map must be updated) |
| §4 Repository structure | [`docs/agents/04-repository-structure.md`](docs/agents/04-repository-structure.md) | Finding where code, docs, plans, or scripts live |
| §7 Task-to-file navigation | [`docs/agents/07-task-to-file-navigation.md`](docs/agents/07-task-to-file-navigation.md) | Deciding which files to edit for a common change (workers, Teams/Recall, UI, APIs) |
| §8 Data model and external identifiers | [`docs/agents/08-data-model-and-external-identifiers.md`](docs/agents/08-data-model-and-external-identifiers.md) | Schema, migrations, external IDs, data flow |
| §9 Container and service inventory | [`docs/agents/09-container-and-service-inventory.md`](docs/agents/09-container-and-service-inventory.md) | Which services/projects exist and where they run |
| §11 Intentional quirks and non-obvious decisions | [`docs/agents/11-intentional-quirks.md`](docs/agents/11-intentional-quirks.md) | **Before changing any behavior** that looks odd — model routing, providers, answer search, reports, uploaded documents, employee access, migrations, MCP, Teams, Chinese |
| §12 Credentials and environment | [`docs/agents/12-credentials-and-environment.md`](docs/agents/12-credentials-and-environment.md) | Env vars, secrets, 1Password, local `.env.local`, production database access |
| §13 Deployment, incl. **Release & CI/CD policy** | [`docs/agents/13-deployment.md`](docs/agents/13-deployment.md) | **Before any commit, push, branch/PR decision, deploy, worker deploy, or migration** — it holds the binding branch model, release path, and migration-path rules |
| §14 Critical incidents | [`docs/agents/14-critical-incidents.md`](docs/agents/14-critical-incidents.md) | Investigating a bug/incident; touching providers, migrations, Drizzle journal, batch, webhooks, or Entra secrets |
| §15 Pending work | [`docs/agents/15-pending-work.md`](docs/agents/15-pending-work.md) | Continuing unfinished work, choosing what to do next, or updating status |

Always-read rules that stay in this file: §0, §1, §2, the five-minute orientation, task
declaration, §3a handoffs, §5 Prime Directive, §6, §10 ignore rules, and the host/server
boundary at the end.

## Five-minute orientation

Open the [knowledge map](docs/knowledge-map.md) for evidence and policy decisions used in Oracle engineering.

If you are new to this repo, read only this path first:

1. `README.md` for the repo shape.
2. This file through §10 for operating rules, what to touch, external IDs, services, and ignore rules (§4 and §7–§9 are in the `docs/agents/` files named in §3).
3. The files in `HANDOFF.d/`, newest first (`HANDOFF.md` is only a pointer to that folder).
4. The single topic doc named by the §3 documentation map (`docs/agents/03-documentation-map.md`).

Do not open every Markdown file. Most tasks need `AGENTS.md` plus one topic doc and the affected source files.

## Task declaration

Before changing files, run `ai-task-gates start --class <class>`. Before a
protected action, use `ai-task-gates check --before <action>`. The repository
declaration keeps rulebooks, managed-platform release files, and the canonical
Oracle migration path under their existing stronger controls; it does not
replace the workflow, migration, review, or owner-authorization rules below.
The command is installed by the public `popcre/ai-devops` recovery toolkit. If
it is unavailable, restore that toolkit from its `docs/restore-from-zero.md`
procedure before editing this repository.

## 3a. Handoffs — `HANDOFF.d/` and the successor rule

Handoffs live as one write-once file per session under `HANDOFF.d/`, named
`<UTC-timestamp>-<machine>-<agent>-<slug>.md`. Root `HANDOFF.md` is a static
pointer and is never rewritten. The full standard is
`templates/system/handoff-standard.md` in `u2giants/ai-devops`.

**A file's presence means the workstream is OPEN.** That only stays true if
finished files are removed, so removal is part of the work, not paperwork:

- **Write:** each session creates exactly ONE new file. Never edit or delete
  another session's file for any reason other than the successor rule below.
- **Successor rule (this is what stops the pile-up).** The session that finishes
  the NEXT step of a workstream deletes the PREVIOUS step's file, in the same
  commit that finishes that step. A session almost never retires its own file,
  because it writes the handoff precisely when the work continues past it.
  Delete only when all three hold, and say so in the closing report:
  1. the predecessor's status line says its work was committed and pushed, and
     you verified those commits are on `main`;
  2. every still-open obligation it names is carried forward — into the plan's
     STATUS table or drift log, or into YOUR new file;
  3. nothing in it is a decision or dead end recorded nowhere else.

  If any one fails, keep the file and say which one failed. Git history preserves
  every deleted handoff, so nothing is ever lost.
- **Multi-phase plans are the trap.** A plan executed as P0…P8 or F0…F6 produces
  one handoff per phase. Without the successor rule that is nine open files for
  ONE workstream. The plan document is the durable record; the handoff is only
  the baton. Retire the baton you just took.
- **Legacy archive retired (2026-11-11).** The pre-2026-08-06 archive handoff was deleted once the `GAP-1`…`GAP-14` and `REL-1`…`REL-9` registers were confirmed to live in `plan_deferred_product_and_infrastructure_gaps.md` and `plan_repo_reliability_and_release_gaps.md`. Dead ends from it and the other retired pre-Company-Map handoffs: [`docs/history/retired-handoffs-2026-11-11.md`](docs/history/retired-handoffs-2026-11-11.md).
- **No handoff count cap:** Albert's August 13, 2026 ruling, preserved in the
  `handoff-writer` skill, supersedes the former five-file threshold. Retire only
  eligible predecessors under the successor rule; retain unrelated open work.
  Stale handoffs whose issues are closed must be reconciled by their owners.

## 5. Prime Directive: custom-code boundary

Our custom code lives here:

- `apps/web/app/**`
- `apps/web/lib/**`
- `apps/brain/**`
- `packages/**`
- `docs/**`
- `.github/workflows/**`
- root project docs/config files such as `README.md`, `AGENTS.md`, `CLAUDE.md`, `.env.example`, `vercel.json`, `turbo.json`

Everything else requires justification before touching.

Specific boundaries:

- Do not edit `node_modules/`.
- Do not hand-edit generated Drizzle files under `packages/db/migrations/0*.sql`. The one exception is trimming a new one before it is first applied or committed ([why](docs/agents/11-intentional-quirks.md#the-drizzle-snapshot-does-not-match-schemats--trim-every-generated-migration)).
- Do not scatter project logic into `apps/web/components/ui/*`; extend behavior from app-owned files instead.
- Do not change `oracle_master_spec.md` casually; if code and spec conflict, record the conflict in `DECISIONS.md`.

## 6. Core modification inventory

| File | Change made | Why it was necessary | Risk during upgrades |
|---|---|---|---|
| _(none)_ | — | No framework/vendor files are intentionally patched in this repo. | — |

## 10. What to ignore

Do not load these into AI context unless a task explicitly requires them:

- `node_modules/`
- `apps/web/.next/`
- `out/`
- `build/`
- `dist/`
- `.turbo/`
- `.vercel/`
- `.trigger/`
- `supabase/.temp/`
- `.cache/`
- `coverage/`
- `.claude/`
- `.playwright-mcp/`
- `pnpm-lock.yaml` unless dependency resolution itself is the task
- `packages/db/migrations/0*.sql`
- `packages/db/migrations/meta/`
- `.env.local`
- `oracle_master_spec.md` unless product/spec alignment is the task
- `oracle_ai_architecture_prompt caching.md` unless AI architecture or prompt-cache retrofit history is the task
- `china_imp.md` unless the task is the China bilingual claim layer / claim translation / recertification

For orientation, follow the documentation map near the top of this file. Do not load broad source files such as `packages/db/src/schema.ts` unless the task needs that subsystem.

## Host / server changes — do NOT make them here

The `hetz` server's host/OS layer is managed by **Ansible** in **[`u2giants/ansible`](https://github.com/u2giants/ansible)**.
To change the server (packages, users, firewall, DNS, Docker *engine* config, system cron,
systemd units, Cloudflare Tunnel 1, the backup watchdog), **open a PR there** and let CI apply
it — **never** SSH into the box and hand-edit it. Manual changes are drift and get reverted by
the next apply. See [`u2giants/ansible/AGENTS.md`](https://github.com/u2giants/ansible/blob/main/AGENTS.md).

This repo is **not** the host layer. Its own changes belong here and deploy through their normal
pipeline (e.g. Coolify). Don't put host-level changes here, and don't manage this service's
container with Ansible. Scope boundary: **Ansible owns the host; Coolify owns the apps.**
