---
issue: 3324
status: OPEN
owner: antigravity/greenfield-operational-brain-plan
---

# Handoff — Greenfield Operational Brain & Dedicated Ashburn Postgres Plan (#3324)

Reciprocal implementation plan: [`plan_oracle_greenfield_operational_brain.md`](https://github.com/u2giants/theoracle/blob/main/plan_oracle_greenfield_operational_brain.md) (branch `antigravity/greenfield-operational-brain-plan` until merged to `main`).
Parent issue: [`u2giants/theoracle#3324`](https://github.com/u2giants/theoracle/issues/3324) · Stage sub-issues: [`#3325`](https://github.com/u2giants/theoracle/issues/3325)–[`#3332`](https://github.com/u2giants/theoracle/issues/3332).

---

## 0. ⚠️ BUSINESS DECISIONS ONLY THE OWNER CAN MAKE

**Instruction to the next session:** Before starting Stage 2 or Stage 5, check whether any item below still lacks owner input or credentials in 1Password (`vibe_coding`), and if more than one business question is open, present the whole list to Albert in **one** message via the `Questions for Albert` inbox (never ask technical approvals).

### Blocking only specific downstream stages (Stage 1 `#3325` needs NO owner input and starts immediately)

- **Clarify `"Mistral 4 Nano"` in the `#3109` / Stage 5.1 extraction bake-off (blocks only that one candidate slot in Stage 5.1 [`#3329`](https://github.com/u2giants/theoracle/issues/3329); already tracked on [`#3109`](https://github.com/u2giants/theoracle/issues/3109)):** In [`plan_oracle_follow_the_work_trial.md`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/plan_oracle_follow_the_work_trial.md#L103), `"Mistral 4 Nano"` matched no model ID on OpenRouter or web documentation, so no substitute was guessed. **Recommendation:** run the remaining 13 qualified candidates if `"Mistral 4 Nano"` is not clarified before Stage 5.1, or include the exact Mistral model ID Albert names.
- **Stage 5.3 expanded 4-arm blind trial spend ceiling if it exceeds `#3109`'s approved `$25` cap (blocks Stage 5.3 [`#3329`](https://github.com/u2giants/theoracle/issues/3329) only if total trial cost exceeds `$25`):** Albert approved `$25` for `#3109` (`Q227`, 2026-12-31). Adding open/stuck historical cutoff work and Arm B incremental observations alongside Arm D (`~$5.60`) may fit inside `$25` if a cheap extraction model wins Stage 5.1, or reach `~$35–$45` if a mid-tier model wins. **Recommendation:** price Arm B exactly after Stage 5.1 picks the winning extraction model; ask Albert only if the measured total exceeds the already-approved `$25`.

### Already settled — do NOT re-ask

- **2026-12-31 (Albert, chat):** Reject a 3rd in-place refactor of `cmap`; execute the Greenfield Operational Brain (`ops`) plan tracked under parent [`#3324`](https://github.com/u2giants/theoracle/issues/3324) and stage child issues [`#3325`](https://github.com/u2giants/theoracle/issues/3325)–[`#3332`](https://github.com/u2giants/theoracle/issues/3332).
- **2026-12-31 (Albert, chat):** `$200+/month` 16 GB Supabase is ruled out. Self-host a **Postgres-only** database on a separate dedicated Hetzner Ashburn server attached to a Hetzner Private Network with `hetz`; keep The Oracle web app on Vercel and the Python brain on `hetz`; use **DigitalOcean Spaces** for file storage and **Microsoft SSO** directly for login, retiring Oracle's Supabase project completely.
- **2026-12-31 (Albert, `Q227`, [`DECISIONS.md`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/DECISIONS.md#L23-L32)):** Approved up to `$25` for `#3109`, on condition that no generative model extracts information unless it beats `ScaleDown Extract` and extract-capable decision models in a logged `bake-off-log` comparison.
- **2026-12-30 (Albert, [`DECISIONS.md`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/DECISIONS.md#L17-L21)):** Decision models do front-door sorting (private yes/no, wholesale-importing operations yes/no, multiple-choice domain).
- **2026-12-13 & 2026-12-24 (Albert, [`docs/owner-rulings.md`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/docs/owner-rulings.md#L150-L204)):** Oracle may learn company-wide from email, Teams chats/files, and private ClickUp tasks/files, but **no user ever sees raw emails, Teams chat text/file names, or private ClickUp texts/titles**.
- **2026-12-11 (Albert, `#1363`, [`docs/owner-rulings.md`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/docs/owner-rulings.md#L205-L213)):** POP Admin AI Settings is the only place for models, endpoints, and keys (zero hardcoded model names or fallbacks in code).
- **2026-12-08 (Albert, [`AGENTS.md`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/AGENTS.md#L45-L47)):** Quality before price—never choose a model or tool for lower cost without blind parity-or-better proof on real POP inputs.

---

## 1. What this application is

The Oracle (`https://oracle.designflow.app`, repository [`u2giants/theoracle`](https://github.com/u2giants/theoracle), branch `main`) is POP Creations / Spruce Line's internal Company Brain. It ingests M365 Exchange mail, Teams chats, Teams meeting transcripts (Graph + Recall.ai), ClickUp tasks/Docs/attachments, uploaded Office/PDF files, POP's business rules ([`popcre/shared-db`](https://github.com/popcre/shared-db)), DesignFlow PLM (`dflow_prod`), and ColdLion ERP (`coldlion`) to answer staff questions with citations, spot overdue or misrouted work early, and discover systemic stage delays for the owner. Runtime today: Next.js 16 on Vercel (`apps/web`), Python 3.12 FastAPI + worker + FalkorDB on Coolify (`hetz`, host managed by [`u2giants/ansible`](https://github.com/u2giants/ansible)), and Supabase (being retired in Stage 2 `#3326` in favor of dedicated Ashburn Postgres + DigitalOcean Spaces + direct Microsoft Entra SSO).

---

## 2. What we set out to do this session, and why

Albert ordered a full-codebase read against [`oracle_brain_broken.md`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/oracle_brain_broken.md) with zero sacred cows to determine why the central logic fails, decide between a 3rd refactoring and a greenfield project via multi-model debates (Codex `gpt-6.2-sol` `medium` and Claude CLI `claude-opus-5-6` `medium`; then Codex `gpt-6.3-astra` `medium`, `GLM-5.4`, and `DeepSeek` on FalkorDB/GraphRAG/Postgres relationships; then 5 unanchored independent stack & Google Doc reviews including Claude CLI `claude-opus-5-6` `low`), settle affordable database hosting (`hetz` capacity vs. dedicated Ashburn Postgres), and write a self-contained implementation plan broken into linked GitHub parent + stage child issues.

---

## 3. Current state — what is true right now

- **Production code untouched:** Zero runtime behavior was changed in this planning session. Canonical `main` was pulled to [`ecefeaac2415`](https://github.com/u2giants/theoracle/commit/ecefeaac2415).
- **GitHub issue tree created and linked live:**
  - Parent [`#3324`](https://github.com/u2giants/theoracle/issues/3324) with eight native GitHub Sub-Issues in execution order: Stage 1 [`#3325`](https://github.com/u2giants/theoracle/issues/3325), Stage 2 [`#3326`](https://github.com/u2giants/theoracle/issues/3326), Stage 3 [`#3327`](https://github.com/u2giants/theoracle/issues/3327), Stage 4 [`#3328`](https://github.com/u2giants/theoracle/issues/3328), Stage 5 [`#3329`](https://github.com/u2giants/theoracle/issues/3329), Stage 6 [`#3330`](https://github.com/u2giants/theoracle/issues/3330), Stage 7 [`#3331`](https://github.com/u2giants/theoracle/issues/3331), and Stage 8 [`#3332`](https://github.com/u2giants/theoracle/issues/3332).
- **Plan, router updates, and this handoff:** Authored on branch `antigravity/greenfield-operational-brain-plan` (intended `main` URL: [`plan_oracle_greenfield_operational_brain.md`](https://github.com/u2giants/theoracle/blob/main/plan_oracle_greenfield_operational_brain.md)) and queued via pull request to `main`. All 22 implementation steps (`1.1`–`8.3`) are `⬜ open`, starting at **Step 1.1** (`#3325`).

---

## 4. Everything we tried that did NOT work (and dead ends ruled out)

1. **Saying "Delete GraphRAG and FalkorDB immediately on Day 1":** Cross-examination by Codex `6.3-astra`, `GLM-5.4`, and `DeepSeek` proved two flaws in a naive Day-1 drop: (a) [`answer.py#L2510-L2541`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/apps/brain/brain/answer/answer.py#L2510-L2541), [`answer.py#L3241-L3345`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/apps/brain/brain/answer/answer.py#L3241-L3345), [`impact.py#L206-L250`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/apps/brain/brain/answer/impact.py#L206-L250), and [`playbook.py#L191`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/apps/brain/brain/playbook.py#L191) still query FalkorDB unless `/answer` is switched to a built `Off` mode first; and (b) `Full` beat `Off` 13–4 on factual pairs in [`2026-12-28-fresh-search.md`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/evals/bakeoffs/2026-12-28-fresh-search.md#L27-L38) despite `_render_graph` ([`answer.py#L5596-L5619`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/apps/brain/brain/answer/answer.py#L5596-L5619)) lacking quote IDs. Solution: freeze builders + ship a proper `Off` mode in Stage 1, rebuild **typed, quote-citing SQL graph retrieval** in Stage 6, and delete `oracle-falkordb` only after live p95/p99 + quality benchmarks pass.
2. **Linking `ops.edge_support` foreign keys to `cmap.chunk(id, source_id) ON DELETE CASCADE`:** Proposed in DeepSeek Round 1, then refuted and withdrawn in Round 2 because [`ingest.py#L1084-L1095`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/apps/brain/brain/intake/ingest.py#L1084-L1095) creates a new `cmap.source` version on every reply and [`read/pipeline.py#L185-L232`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/apps/brain/brain/read/pipeline.py#L185-L232) deletes/recreates chunks, wiping supports on unchanged messages and forcing [`order_history.py#L296-L339`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/apps/brain/brain/extract/order_history.py#L296-L339) into fake prose chunks.
3. **Hosting 16 GB Postgres on Supabase (`~$225/mo`) or on `hetz`:** Live SSH inspection showed `hetz` runs 38 containers, uses `7.4 GiB` swap, and its root disk is **`89%` full (`26 GiB` free)**—while `oracle-brain` (`11.28 GiB`) + `oracle-falkordb` (`1.04 GiB`) alone consume `12.32 GiB` of `hetz`'s `30.6 GiB` RAM. Sharing `hetz` risks PopDAM/PopCRM outages; upgrading `hetz` in Ashburn jumps to `~$279/mo`; a separate 16 GB Hetzner Ashburn Postgres-only box on a free Private Network costs `~$69/mo` (`<1 ms` RTT).
4. **Adopting the external Google Doc stack (`LangGraph`, `Mem0`/`Zep`/`Graphiti`, Leiden+RAPTOR, 75–80% intake drop, human Certify UI, raw-email links) as-is:** Rejected 5–0 across independent model evaluations for repeating Problems 3, 8, 9, 13, 14, 19, 22, 30, 34 and violating POP's raw-mail privacy and "minimize human work" rules.

---

## 5. Root causes and key findings

- **Fail-open privacy middleware for non-`cmap` IDs ([`mail_privacy.py#L398-L404`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/apps/brain/brain/mail_privacy.py#L398-L404)):** `redact_mail` inspects only `cmap.source` and `cmap.chunk` IDs; unrecognized `ops` IDs pass through unredacted unless Stage 3.2 updates it to fail closed.
- **ClickUp events hidden inside `flat.py` ([`extract/flat.py#L779-L784`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/apps/brain/brain/extract/flat.py#L779-L784)):** Freezing `classify_extract` without splitting out `extract_clickup_header` would silently drop ClickUp structured events.
- **Why Postgres graph lookups looked slow ([`sql/001_cmap.sql#L74-L84`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/apps/brain/brain/sql/001_cmap.sql#L74-L84), [`relation_lookup.py#L16-L43`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/apps/brain/brain/relation_lookup.py#L16-L43)):** `cmap.relation` had no entity columns and double-joined the 11.3M-row `cmap.mention` table on every hop. Direct `bigint` `(from_node_id, rel_type, to_node_id)` covering indexes solve this.
- **`late_samples.py` post-mortem & withdrawal bugs ([`late_samples.py#L239-L243`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/apps/brain/brain/late_samples.py#L239-L243), [`late_samples.py#L336-L342`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/apps/brain/brain/late_samples.py#L336-L342), [`source_text.py#L202-L205`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/apps/brain/brain/source_text.py#L202-L205)):** Drops open Samples without photos, filters mail by thread day 1, and omits withdrawal cleanup for `reading.proof` quotes.

---

## 6. Exact next steps

1. **Execute Stage 1 ([`#3325`](https://github.com/u2giants/theoracle/issues/3325)) — Steps `1.1`, `1.2`, `1.3` in [`plan_oracle_greenfield_operational_brain.md`](https://github.com/u2giants/theoracle/blob/main/plan_oracle_greenfield_operational_brain.md):** Ship `BRAIN_LEGACY_GRAPHRAG_FROZEN`, standalone ClickUp header events, `indexed_unextracted` + `BRAIN_ANSWER_MAP_MODE=off`, `sample_delay` withdrawal cleanup, and append-only mail revisions + span credential redaction. *You'll know it worked when* `uv run pytest` passes all new Stage 1 tests, live Coolify `oracle-brain` memory drops from `~11.3 GiB` to `< 3 GiB` with `0` GraphRAG jobs claimed, and paired 20-question `/answer` checks pass live.
2. **Execute Stage 2 ([`#3326`](https://github.com/u2giants/theoracle/issues/3326)) — Steps `2.1`, `2.2`, `2.3`:** Open the [`u2giants/ansible`](https://github.com/u2giants/ansible) PR provisioning the 16 GB Hetzner Ashburn Postgres server + Private Network + `Backrest` backups (with a restore drill), wire `SpacesStorage` (DigitalOcean Spaces) + direct Microsoft Entra OIDC, split `oracle-api` and `oracle-worker` in [`compose.coolify.yaml`](https://github.com/u2giants/theoracle/blob/ecefeaac2415/apps/brain/deploy/compose.coolify.yaml), and retire Oracle's Supabase project. *You'll know it worked when* `<1 ms` private-LAN Postgres queries, Spaces SHA-256 object parity, and live Microsoft SSO login pass with zero Supabase connections.
3. **Continue Stages 3–8 ([`#3327`](https://github.com/u2giants/theoracle/issues/3327)–[`#3332`](https://github.com/u2giants/theoracle/issues/3332)) in `STATUS` order,** taking context cuts after Stages 2, 4, 6, and 8.

---

## 7. Constraints and gotchas in force

- `.ai-devops/task-gates.json` classifies `AGENTS.md`, `HANDOFF.d/**`, and `plan_*.md` as `code` (not `prose`)—declare `ai-task-gates start --class code` (or `deployment` / `shared-db` when touching workflows or `packages/db/src/schema.ts`).
- Host/OS/Postgres-server provisioning goes exclusively through [`u2giants/ansible`](https://github.com/u2giants/ansible) PRs (`AGENTS.md` host boundary).
- Public repo (`u2giants/theoracle`): zero concrete IPs, raw project refs, employee names/emails, or private quotes in tracked files or GitHub issues.
- Zero hardcoded models (`#1363`), exact POP standard terms (`popcre/shared-db`), no holds `> 30m`, and no future-dated multi-day soak windows (`2026-12-28`, `2026-12-30` rulings).

---

## 8. Access and environment

- GitHub CLI (`gh`) authenticated as `u2giants`; SSH to `ai@hetz` working; Google Drive CLI (`gdrive`) authenticated; 1Password MCP (`vibe_coding` vault) available via `op_run` for runtime/provider secrets (never print values; private non-credential bake-off zips live in `Dropbox/ai/bake-offs/theoracle/`).

---

## 9. Open questions and risks

- All architectural decisions are locked (`2026-12-31`) in [`plan_oracle_greenfield_operational_brain.md`](https://github.com/u2giants/theoracle/blob/main/plan_oracle_greenfield_operational_brain.md) §8.
- Primary technical risk is message-to-work joining precision on 40-item/informal threads (`Stage 5.3` `85% / 80%` gate) and live 16 GB Ashburn Postgres high-fanout traversal latency under concurrent worker load (`Stage 6.2` `p95 <= 250 ms` gate before deleting `oracle-falkordb`).

---

## Part (b) — Sub-Agent Ledger (Read-Only Planning Audit)

1. **`Schema and Intake Auditor` (`research` subagent, read-only):** Audited `packages/{db,auth,shared}`, `apps/brain/brain/sql/001..202`, `source_text.py`, `visibility.py`, `mail_privacy.py`, `intake/*`, `read/*`, and `meetings/*`. Confirmed `public` has only 6 employee tables, `office.py:_sheet_rows` parses typed cells before `_grid_chunks`, and ~30 Layer-5 rollup tables/triggers exist solely to sustain `cmap` GraphRAG. Status: **finished** (0 edits, no worktree).
2. **`Extraction and Graph Auditor` (`research` subagent, read-only):** Audited all 59 prompt files, `extract/*`, `resolve/*`, `graph/*`, `contradictions.py`, `process_pass.py`, `flow_understanding.py`, `late_samples.py`, and `item_trace.py`. Confirmed 40+ map-building prompts omit POP's business purpose/glossary, `relations_messages.md` manufactures actor-less `APPLIES_TO` edges by instruction, and `exchanges.py` / `understanding.py` lack worker handlers. Status: **finished** (0 edits, no worktree).
3. **`Answer API and Web Auditor` (`research` subagent, read-only):** Audited `answer/*`, `feedback.py`, `corrections.py`, `recommend/*`, `interview/*`, `eval/*`, `llm.py`, `provider_registry.py`, `api/*`, and `apps/web/**`. Confirmed `apps/web` has zero direct SQL queries to `cmap.*`, `answer.py` ignores `level=0` topic reports and strips uncited `_render_graph` claims, and `apply_correction_note` piles on `.txt` sources without retracting wrong beliefs. Status: **finished** (0 edits, no worktree).
