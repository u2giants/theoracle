---
issue: 768
status: OPEN
owner: docs/handoff-768-plan-review
---

# Handoff — #768 plan reviewed against 24 sources, debated with GLM and DeepSeek, rewritten (nothing built)

Written 2026-12-01 9:41 PM EST by a Claude session on edge-dev3. It complements, and does not replace, the registering handoff [2026-12-02T0131Z-edge-dev-antigravity-context-layer-phase0-done.md](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-02T0131Z-edge-dev-antigravity-context-layer-phase0-done.md), which this session did not edit.

## 0. BUSINESS DECISIONS ONLY THE OWNER CAN MAKE

**Blocking:** none. Step 1.1 can start now.

**A wrong guess is recoverable:** none open.

**Already settled — do NOT re-ask (all Albert, 2026-12-01):**
- No hand-kept wiki; knowledge comes only from messy emails, Teams chats, ClickUp activity and chats with employees (repeated 8:59 PM EST).
- Eval (test) questions are scoped to one department and approved by that department's designated approver, not by Albert alone — "questions have to be scoped to a department and that department head has to approve" (9:22 PM EST).
- He named an approver for each of the 13 departments (9:28 PM EST) and said a Product Design question covering both divisions goes to the licensed-division approver (9:32 PM EST). The names are in the Claude private memory note `oracle-eval-question-approvers` on this machine and are deliberately not in this public repository. If that note is unavailable to the session that builds Step 5.5, that is the one thing to ask Albert for again, in one message.
- A generic first name in a document is not a security issue (9:35 PM EST). Do not scrub first names from the plan.
- Retention windows: not wanted; keep indefinitely (`#520` H4).

## 1. What this application is

The Oracle is POP Creations' "company brain": it reads documents, meeting transcripts, ClickUp tasks, Teams chats and emails, builds a map of how the company works, and answers staff questions with quotes. Repository [u2giants/theoracle](https://github.com/u2giants/theoracle) (public). `apps/brain` is the Python service and worker (Coolify, https://oracle-brain.designflow.app); `apps/web` is the Next.js site (Vercel, https://oracle.designflow.app); data lives in Oracle's own Supabase Postgres schema `cmap`; FalkorDB holds a rebuildable graph copy. Full orientation: [AGENTS.md](https://github.com/u2giants/theoracle/blob/main/AGENTS.md).

## 2. What this session set out to do, and why

Albert asked whether the software, after the improvement plan on [issue 768](https://github.com/u2giants/theoracle/issues/768) is built, will contain all the good ideas from 24 articles he supplied; then to debate the plan plus proposed additions with GLM and DeepSeek; then whether the technology stack (FalkorDB, GraphRAG) is right; then to have the plan rewritten to the implementation-plan standard and posted to the issue.

## 3. Current state — what is true right now

- The plan is [plan_context_layer_and_messy_stream_brain.md](https://github.com/u2giants/theoracle/blob/main/plan_context_layer_and_messy_stream_brain.md), rewritten and merged to `main` by [PR 781](https://github.com/u2giants/theoracle/pull/781) (earlier interim PRs 777, 778, 779, 780, all merged). Verified after merge: 28 step headings match 28 STATUS rows; every unbuilt step has role, dependencies and a verification gate; the old bolt-on revision list is gone.
- Phase 0 (Steps 0.1, 0.2) was already done by an earlier session. **Steps 1.1 through 9.2, including new Steps 3.4 and 5.5, are all unbuilt.** No application code changed in this session; docs only.
- Issue 768 carries four comments from this session, the last being the [rewrite notice](https://github.com/u2giants/theoracle/issues/768#issuecomment-7333068023).
- Nothing is deployed by this session; nothing is uncommitted.

## 4. Everything we tried that did NOT work

- **My four proposed additions were mostly wrong.** I claimed the plan lacked (a) concept owners, (b) decision lineage, (c) a scheduled known-answer regression, (d) retention rules. GLM and DeepSeek showed from the code: (c) already exists as the nightly gate; (a) and (b) are mostly already in the plan's schema; (d) contradicts the owner. Do not re-propose them. What survived is in Steps 3.1, 4.2 and 5.5.
- **First attempt at recording revisions was a bolt-on list** (V1–V13) in the STATUS section. Albert asked whether the plan had been rewritten with the plan-writing standard; it had not. The list was then folded into the steps and removed. Do not add revision lists again; edit the step.
- **GLM "high" effort:** the `ai-glm` tool has no effort setting; the brief asked for highest effort in words. GLM took about 14 minutes for round one.
- **Three sources were not fully read:** the YouTube video (description and chapters only), the 2014 van der Aalst and Verbeek paper (publisher blocked it), and the Fellow link (host dead; the canonical fellow.ai article was read instead). Reddit cannot be read from this environment at all.
- **`ai-doc-safety` fails on this repository** for reasons that predate this session (older handoffs and one older plan contain a project identifier and endpoint the checker flags). None of the failures are in files this session touched. Not fixed here; see section 9.

## 5. Root causes and key findings

- **Relationships are weak because of extraction, not FalkorDB.** Production read on 2026-12-01 9:33 PM EST: 75,788 of 83,266 current relations (91%) are the catch-all type `APPLIES_TO`; about 7,500 are structural; 394 of 1,022 Person entities have any relation. Full counts are in Step 3.4 of the plan.
- **The nightly quality gate exists and is dormant.** [brain-quality.yml](https://github.com/u2giants/theoracle/blob/main/.github/workflows/brain-quality.yml) and [eval/gate.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/eval/gate.py) run nightly, but no question is approved, so it measures nothing. Every before/after quality number the plan asks for depends on Step 5.5.
- **Live routing bug:** `gap_target()` in [contradictions.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/contradictions.py) routes a disputed fact to whoever is mentioned most (the `#474` bug) and stores a job title where a name is expected. Fix is in Step 3.1.
- **Plan defects found by the reviewers and now fixed in the plan text:** undefined `admin_feed` (it is `cmap.proactive_run`), usage learning defaulting on, no precision gate before decisions enter answers, lexical search that required every word, company text seeded in public SQL, no cost ceiling on the outside-assistant endpoint, coverage that could silently regress in Phase 9.
- **Plan line numbers are stale.** They predate Phase 0; `answer.py` moved about 40 lines. Find targets by function name.
- **Reviewer split left unresolved:** DeepSeek wanted a stored, quote-validated `relies_on_decision_ids` column and an accountable-role column on `process_flow`; the plan takes GLM's zero-schema versions. Recorded in section 7 of the plan with the reopen condition.
- **Stack verdict given to Albert:** keep Postgres and the community-summary method; add keyword search (already Step 5.1); a re-ranking step is worth trying only if the gate shows it helps; FalkorDB could be removed later because only about ten simple graph queries use it, but that is not urgent and not in the plan.

## 6. Exact next steps

1. Open a fresh lead session with the launch prompt at the bottom of the plan. You will know it worked when the session states it is starting Step 1.1.
2. Build Step 1.1 (`046` tables) exactly as written. You will know it worked when `cd apps/brain && uv run pytest tests/test_schema.py` passes with the new tables in `EXPECTED_TABLES`.
3. Continue in STATUS order. Three features must stay off until their named evidence exists: decisions in answers (Step 4.2 50-record sample at 90%), relation re-typing (Step 3.4 200-row audit at 25%), usage learning.
4. When Step 5.5 is built, enter the approver names at runtime from the private memory note (section 0), then ask each approver to approve drafts. You will know it worked when a dispatched "Brain quality" run records a non-empty run with per-department scores.

## 7. Constraints and gotchas in force

All of section 11 of the plan applies. In particular: the repository is public (no message text, staff emails or credentials); no frontier models on bulk message processing; every fact needs a verbatim quote; no hold over 30 minutes; never push to `main`; reviews are advice only; do not duplicate `#520` work ([plan_oracle_repair_and_consultant_upgrade.md](https://github.com/u2giants/theoracle/blob/main/plan_oracle_repair_and_consultant_upgrade.md)).

## 8. Access and environment

As section 12 of the plan. This session used `gh` as `u2giants`, the read-only `supabase-oracle` connector for the production counts, `ai-glm` (session name `oracle-768-additions`) and `ai-deepseek-agent` (session `20261201-211429-2092228`). No secret was created, read or displayed.

## 9. Open questions and risks

- If approvers do not approve questions, the gate stays dormant and the plan's quality claims stay unmeasured (2026-12-01).
- `ai-doc-safety` fails repository-wide on pre-existing content, so prose pull requests here were merged without that check passing. A technical item for a future session: add the flagged identifiers to the allowlist or reword the old files. Not started.
- Removing FalkorDB was discussed and not decided; it is not in the plan (2026-12-01).
