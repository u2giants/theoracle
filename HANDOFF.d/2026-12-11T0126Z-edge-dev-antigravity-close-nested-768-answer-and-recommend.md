---
summary: "Close-nested coordinator handoff for #768 answer quality (round-3 failed, round-4 fixes merged in #1305 awaiting running == 0 release) and #1297 recommend refresh (#1298 live, post-refill proof blocked on OpenAI API credits)."
kind: handoff
issue: 768
status: OPEN
owner: Antigravity chat (aacf73c2) on edge-dev
read-when: "Coordinating or resuming the remaining #768 Phase 5 answer quality proof and #1297 recommendation refresh live proof."
---

# Close-nested: #768 answer-quality and #1297 recommendation-refresh coordinator (2026-12-10 8:26 PM EST)

## 0. ⚠️ Business decisions only the owner can make

**Blocking (external billing, outside AI authority):**

1. **Refill direct OpenAI API credits?**
   The `recommend` model seat (`openai/gpt-6-luna`) failed live on `2026-12-10 7:05 PM EST` with `HTTP 429: You have no credits remaining`, preventing all 11 recommendation candidates from writing new cards on [issue #1297](https://github.com/u2giants/theoracle/issues/1297). Long `communities` runs seated on `gpt-6-luna` also fail on 429 when credits are empty. **Recommendation: refill direct OpenAI API credits** rather than switching seats to a lower-quality model (`AGENTS.md` quality-before-price rule).

**A wrong guess is recoverable / Not part of this work:** none.

**Already settled — do NOT re-ask:**
- `2026-12-10 1:17 PM EST`: Albert approved removing the four fictional proof documents; all four were deleted and verified absent ([receipt](https://github.com/u2giants/theoracle/issues/768#issuecomment-7595962182)).
- `2026-12-09 ~2:30 PM EST` and `2026-12-10 ~11:40 AM EST`: Albert added Anthropic (Claude API) credit.
- `2026-12-09`: Albert asked for Muse Ember 1.1 as a second grader.
- `2026-12-08`: quality-before-price standing rule for any model seat ([AGENTS.md](https://github.com/u2giants/theoracle/blob/main/AGENTS.md)).
- `2026-12-01`: eval questions are approved per department; not needed here.
- `2026-12-10`: `recommend` priority, duplicate collapse, and level-1/level-2 report lookup fixes were authorized and shipped in [PR #1298](https://github.com/u2giants/theoracle/pull/1298).

Put any new owner-billing blocker status to Albert in one message if OpenAI credits remain empty when starting Task 2.

## 1. What this application is

[The Oracle](https://github.com/u2giants/theoracle) is POP Creations' internal Company Map. It ingests company email, Teams chats, ClickUp tasks/docs/attachments, meeting transcripts, and company documents into Supabase Postgres (`cmap` schema), builds graph community reports (`communities`), generates management recommendation cards (`recommend`), and answers staff questions with verbatim-quoted citations. Moving parts: the Next.js web app on Vercel (`apps/web`), the Python brain service on Coolify (`apps/brain`, service `oracle-brain`, app UUID `uge6pfm4qapktivto4981mtg`, `https://oracle-brain.designflow.app`, image `ghcr.io/u2giants/theoracle-brain` pinned via `BRAIN_IMAGE_TAG`), Supabase Postgres/Auth/Storage, and FalkorDB.

## 2. What this tree set out to do, and why

Complete both open workstreams carried from the [predecessor coordinator handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T2240Z-edge-dev4-claude-close-nested-768-answer-quality.md):
1. **Task 1 (#768 Phase 5 answer quality):** Check what Albert's earlier Codex chat (`01a26129`) already finished, complete the live round-3 answer-quality evaluation and grading (target: Codex passes at least 7 of 8 with at least 0.90 mean independently verified support, stopping after at most two new failed rounds), fix any remaining failure modes if needed, update Phase 5 STATUS/drift, and retire predecessor handoffs once live proof passes.
2. **Task 2 (#1297 recommendation refreshes):** Unblock `recommend` jobs stuck behind ~1,993 `decisions` jobs in `main` lane, collapse duplicate empty-payload refreshes into one, release through the `#768` slot, and prove one `recommend` job completes reading the post-fixture-removal reports.

## 3. Current state — what is true right now

- **Production live brain image:** `57406938a2ba0f595b09996407c5e6d96643ffad` (deployed `2026-12-10 7:04 PM EST` by Task 2 / PR `#1298`; `/health` `{"ok":true,"db":true,"graph":true}`; `/worker/drain` confirmed `draining: false` at `8:22 PM EST`; `#768` release slot is free).
- **Task 1 state:** Albert's Codex chat (`01a26129`) had already merged [PR #1253](https://github.com/u2giants/theoracle/pull/1253) (`dfe4b79e`) and written [the answer-proof handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T1951Z-edge-dev4-codex-768-answer-proof.md), and `#1253` + `#1272` were live on `c2ca7df3`. Child 1 ran the round-3 live evaluation (`6:16–6:50 PM EST`, 28/28 answered, 0 fixture hits), which **failed Codex `0/8`** (`70.1%` / `72.3%` verified support), merged round-4 fixes in [PR #1305](https://github.com/u2giants/theoracle/pull/1305) (`186fd6ad`, GHCR image published), and then hit `running > 0` on production drain attempts (`7:27–8:19 PM EST`), wrapping up with [the round-4 proof handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-11T0125Z-edge-dev-antigravity-768-answer-round4-proof.md) in [PR #1309](https://github.com/u2giants/theoracle/pull/1309).
- **Task 2 state:** Child 2 opened [issue #1297](https://github.com/u2giants/theoracle/issues/1297), shipped priority queueing + advisory-locked dedupe + newest level-1/2 report lookup in [PR #1298](https://github.com/u2giants/theoracle/pull/1298) (`57406938`), and deployed it live at `7:04 PM EST`. Job `e40002f2` claimed immediately ahead of 2,000+ `decisions` jobs, collapsed 2 duplicate queued `{}` jobs (`8e1bc6fa`, `f340ee2f`), read `graph_version = 106` reports (`candidates: 11`), and reached `done`, **but all 11 candidates failed (`failed: 11, recommendations: 0`)** due to empty direct OpenAI credits (`HTTP 429`). Issue `#1297` was reopened (`OPEN`, `- [ ] live proof`) and wrapped up via [PR #1307](https://github.com/u2giants/theoracle/pull/1307).

## Tree closed

- **Coordinator:** `Antigravity chat (aacf73c2) on edge-dev` — verified every report against GitHub, coordinated the `#768` live-eval window and release slot between children, caught GitHub auto-closing `#1297` on `#1298` merge and had Child 2 reopen it, retired the predecessor coordinator handoff, and wrote this handoff; no task code edited directly.
- **Child 1 ("Task 1 Answer Quality Proof", Antigravity subagent `5a2191d2`, equivalent of nested session):** finished and wrapped up; branches merged (`#1305`, `#1309`) and deleted; subagent worktree clean and closed.
- **Child 2 ("Task 2 Recommend Queue Fix", Antigravity subagent `ff50ddb6`, equivalent of nested session):** finished and wrapped up; branches merged (`#1298`, `#1307`) and deleted; subagent worktree clean and closed.
- **Prior Codex chat (`01a26129`):** verified already finished (`#1253` and `#1273` merged on `main`) before this coordinator tree launched workers.

## Landed (verified merged)

- [PR #1298](https://github.com/u2giants/theoracle/pull/1298) ([57406938](https://github.com/u2giants/theoracle/commit/57406938a2ba0f595b09996407c5e6d96643ffad)) — `recommend` added to `PRIORITY_KINDS`, advisory-locked `_enqueue_recommend()` + `_collapse_queued_duplicates()`, and newest level-1/level-2 report lookup in `_candidates()`; **live on production (`7:04 PM EST`)**.
- [PR #1307](https://github.com/u2giants/theoracle/pull/1307) ([5ae55b88](https://github.com/u2giants/theoracle/commit/5ae55b88557979d61e6878aa53d5ec0e4eec261e)) — `#1297` handoff file (`HANDOFF.d/2026-12-11T0008Z-edge-dev-antigravity-1297-recommend-queue-fix.md`).
- [PR #1305](https://github.com/u2giants/theoracle/pull/1305) ([186fd6ad](https://github.com/u2giants/theoracle/commit/186fd6ad4b6294c8400654fa0decacd9b99bc616)) — round-4 answer fixes (`_global_passages`, `_abstained` preservation, tightened qualifier/timing prompts, widened retrieval/5-function routing); CI passed and GHCR image published ([run 48681592052](https://github.com/u2giants/theoracle/actions/runs/48681592052)), **awaiting release at `running == 0`**.
- [PR #1309](https://github.com/u2giants/theoracle/pull/1309) ([0579e9e2](https://github.com/u2giants/theoracle/commit/0579e9e2411589ce9ebdad016d71adec11b33133)) — Phase 5 STATUS/drift update and round-4 release-proof handoff (`HANDOFF.d/2026-12-11T0125Z-edge-dev-antigravity-768-answer-round4-proof.md`).

## 4. Everything we tried that did NOT work

- **Round-3 live evaluation on `c2ca7df3` (`6:16–6:50 PM EST`):** Eliminated fixture citations (`0` hits) and raised internal API `supported_share` to `0.9839` (`28/28` answered, global `[1.0, 1.0]`, max spread `0.10`), but **failed Codex `0/8` (`70.1%` / `72.3%` verified support)** and **Muse Ember `0/8` / `0/6`** because `_verify_support` deleted supported local claims on partial quotes, dropped `_abstention` when tangential citations survived, `_global_answer` read only incomplete summaries without verbatim chunks, and narrow retrieval excluded key SOPs/transcripts ([numbers-only #768 comment](https://github.com/u2giants/theoracle/issues/768#issuecomment-7604817053)).
- **Releasing `186fd6ad` (`7:27–8:19 PM EST`):** Three 10-minute drains and a 20-minute recheck kept `running > 0` (`communities` `5ffb3927`, `resolve` `6d125009`, `relations` `e64f07a3`, `intake_ingest`), so deployment was aborted without pinning/restarting per [docs/deployment.md](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md) and `draining: false` was verified ([comment](https://github.com/u2giants/theoracle/issues/768#issuecomment-7606408070)).
- **Post-deploy `recommend` generation on `57406938` (`7:05 PM EST`):** Queue priority, duplicate collapse (`2` collapsed), and `graph_version = 106` report lookup all worked live, but all `11` candidates failed (`failed: 11, recommendations: 0`) on OpenAI `HTTP 429: You have no credits remaining`.
- **GitHub PR `#1298` auto-close:** Merging `#1298` auto-closed `#1297` before live recommendation generation passed; caught in coordinator verification and reopened (`OPEN`) with `- [ ] live proof`.
- **Private evidence helper `loss-1253-protected.py`:** Sets `PGDATABASE=$DBURL`, which `psql` rejects; use `loss.py` (`psql "$DBURL"`) instead.

## 5. Root causes and key findings

- **Answer quality root causes fixed in `#1305`:** [answer.py](https://github.com/u2giants/theoracle/blob/186fd6ad4b6294c8400654fa0decacd9b99bc616/apps/brain/brain/answer/answer.py), [lexical.py](https://github.com/u2giants/theoracle/blob/186fd6ad4b6294c8400654fa0decacd9b99bc616/apps/brain/brain/answer/lexical.py), [function_assign.py](https://github.com/u2giants/theoracle/blob/186fd6ad4b6294c8400654fa0decacd9b99bc616/apps/brain/brain/function_assign.py), and the answer/support prompts (`answer_local.md`, `answer_global.md`, `support_check.md`, `support_rewrite.md`) now ground global answers in `_global_passages`, preserve `_abstention` + next-contact guidance, enforce qualifier-preserving citations, and widen retrieval/function routing.
- **Recommendation queue root causes fixed in `#1298`:** [worker.py](https://github.com/u2giants/theoracle/blob/57406938a2ba0f595b09996407c5e6d96643ffad/apps/brain/brain/worker.py#L183-L209) lacked `"recommend"` in `PRIORITY_KINDS`, [communities.py](https://github.com/u2giants/theoracle/blob/57406938a2ba0f595b09996407c5e6d96643ffad/apps/brain/brain/graph/communities.py#L3031-L3068) queued `{}` unconditionally, and [recommend.py](https://github.com/u2giants/theoracle/blob/57406938a2ba0f595b09996407c5e6d96643ffad/apps/brain/brain/recommend/recommend.py#L210-L246) filtered on `MAX(graph_version)` (`107`, level-0 only) instead of each active function's newest level-1 and level-2 reports.

## 6. Open tasks

### Task 1 — Release `#1305` (`186fd6ad`) and run round-4 live answer-quality proof (`#768`)
- State: Round 3 failed Codex `0/8` (`70.1%` / `72.3%` verified support, `0` fixtures). Targeted round-4 fixes merged in [PR #1305](https://github.com/u2giants/theoracle/pull/1305) (`186fd6ad4b6294c8400654fa0decacd9b99bc616`) and the GHCR brain image is published, but production drains at `7:27–8:19 PM EST` could not reach `running == 0` due to active `communities` (`5ffb3927`), `resolve`, `relations`, and `intake_ingest` jobs. Live brain remains healthy on `57406938` (`draining: false`, `#768` slot free).
- Next action: Follow section 6 of [the round-4 proof handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-11T0125Z-edge-dev-antigravity-768-answer-round4-proof.md): once active jobs clear (`running == 0`), claim the `#768` release slot, deploy `186fd6ad4b6294c8400654fa0decacd9b99bc616` (or verified `main` descendant), verify `/health` and `draining: false`, claim the `#768` live-eval window, run smoke + matched round-4 evaluation + `loss.py` + `ember.sh` + Codex (`gpt-6.2-sol`, medium, unchanged 2026-12-09 rubric). Stop after round 4 if it fails (round 3 used 1 of 2 allowed new failed rounds).
- Done when: Codex passes at least 7 of 8 with mean independently verified support at least 0.90 (or round-4 failure counts are posted and stopped per the 2-round cap), signed numbers-only counts are on `#768`, Phase 5 STATUS/drift in [plan_context_layer_and_messy_stream_brain.md](https://github.com/u2giants/theoracle/blob/main/plan_context_layer_and_messy_stream_brain.md) is updated, and all three Phase 5 answer-proof handoffs (`2026-12-10T1746Z-...-round2.md`, `2026-12-10T1951Z-...-proof.md`, `2026-12-11T0125Z-...-round4-proof.md`) are deleted on pass.
- Issue: https://github.com/u2giants/theoracle/issues/768. Resume: fresh from `main`.
- Blockers: active long-running production jobs preventing `running == 0` drain as of `8:22 PM EST` (`2026-12-10`).

### Task 2 — Post-credit-refill live proof and closeout for `#1297` (recommendation refreshes)
- State: [PR #1298](https://github.com/u2giants/theoracle/pull/1298) (`57406938`) is already live on production (`7:04 PM EST`). Priority claiming, duplicate collapse (`2` collapsed), and `graph_version = 106` report lookup (`candidates: 11`) are proven live on job `e40002f2`, which reached `done` at `7:06 PM EST` — however, all `11` candidates failed (`failed: 11, recommendations: 0`) because `openai/gpt-6-luna` returned `HTTP 429: You have no credits remaining`. Issue `#1297` was reopened (`OPEN`, `- [ ] live proof`).
- Next action: Follow section 6 of [the #1297 recommend handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-11T0008Z-edge-dev-antigravity-1297-recommend-queue-fix.md): confirm direct OpenAI API credits have been refilled (no new deploy needed unless `main` changed), ensure one post-refill `recommend` job runs (naturally from `communities` or one `{}` enqueue, never during Task 1's live-eval window), verify `state = 'done'` with `"failed": 0` and zero duplicate `recommend` pile-up, post signed counts-only proof on `#1297`, close `#1297`, and delete `2026-12-11T0008Z-edge-dev-antigravity-1297-recommend-queue-fix.md` under the successor rule.
- Done when: one post-refill `recommend` job completes `done` with `failed: 0` against the latest level-1/level-2 reports, zero duplicate queued `recommend` jobs pile up, `#1297` is closed with all checkboxes satisfied, and its handoff is deleted.
- Issue: https://github.com/u2giants/theoracle/issues/1297 (linked to `#768`). Resume: fresh from `main`.
- Blockers: external billing — direct OpenAI API credits are exhausted (`HTTP 429: You have no credits remaining`); coordinate with Task 1 only if a release is ever needed (none expected).

## 7. Constraints and gotchas in force

- Numbers and IDs only on GitHub (public repo); never post question text, answer text, or company email content. Sign every GitHub post.
- One release at a time through `#768`; wait for `running == 0` per [docs/deployment.md](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md), always confirm `draining: false`, and never restart the brain during another session's live-eval window.
- Supabase session pooler cap is 15 clients (brain holds 13); use at most 1 read-only connection and bounded queries.
- Report EST times from `vps2` (`TZ=America/New_York date`); retry intermittent `ssh vps2` websocket handshakes.
- Quality-before-price standing rule in [AGENTS.md](https://github.com/u2giants/theoracle/blob/main/AGENTS.md): never change `recommend` or answer/grader seats for lower cost without a passing blind test.
- Stop answer-quality rechecks after at most 2 new failed rounds (round 3 failed; round 4 is the final allowed new round before stopping).

## 8. Access and environment

- Production brain: Coolify app `uge6pfm4qapktivto4981mtg` (`https://oracle-brain.designflow.app`), managed via `vps2` (`op`, `psql`, Docker) and 1Password vault `vibe_coding` (exact item references in [round-2 handoff section 8](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T1746Z-edge-dev4-claude-768-answer-quality-round2.md); never echo values).
- Private answer-quality runner scripts and round-1/2/3 artifacts live in directory `oracle-answer-quality-2026-12-09` on `vps2`.

## 9. Open questions and risks

- **2026-12-10 8:26 PM EST — Eval round cap:** Round 3 used 1 of 2 allowed new failed rounds; if round 4 fails Codex `< 7/8` or `< 0.90` mean verified support, stop and report both sets of counts on `#768`.
- **2026-12-10 8:26 PM EST — OpenAI credit exhaustion:** Empty direct OpenAI credits block both Task 2 recommendation generation (`gpt-6-luna`) and `communities` jobs seated on `gpt-6-luna`.
- **2026-12-10 8:26 PM EST — Long active jobs delaying `186fd6ad` release:** `communities` (`5ffb3927`) and `resolve`/`relations`/`intake_ingest` runs can keep `running > 0` for 1–3 hours.
- **2026-12-10 8:26 PM EST — Eval data follow-ups (pre-existing):** `apps/brain/eval/questions.b1.json` references the superseded flowchart filename and `b1-17` has one disputed expected point.

## Child handoffs

- Task 1 (round-4 release & proof): https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-11T0125Z-edge-dev-antigravity-768-answer-round4-proof.md
- Task 2 (`#1297` post-refill live proof): https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-11T0008Z-edge-dev-antigravity-1297-recommend-queue-fix.md
- Still-open Phase 5 predecessors (owned by Task 1 closeout):
  - https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T1746Z-edge-dev4-claude-768-answer-quality-round2.md
  - https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T1951Z-edge-dev4-codex-768-answer-proof.md
