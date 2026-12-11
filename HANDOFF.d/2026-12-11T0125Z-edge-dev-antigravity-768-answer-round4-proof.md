---
summary: "Oracle #768 round-3 live answer check failed (Codex 0/8); round-4 fixes merged in PR #1305 (186fd6ad) and brain image published; production release and round-4 grading await running == 0."
kind: handoff
status: BLOCKED
read-when: Continuing Oracle #768 Phase 5 answer quality release and round-4 live proof
issue: 768
owner: Antigravity chat (5a2191d2) on edge-dev
---

# #768 — Round-3 answer check failed; round-4 fix (`186fd6ad`) awaiting release window (2026-12-10)

## 0. ⚠️ Business decisions only the owner can make

None — nothing in this workstream needs the owner.

**Already settled — do NOT re-ask:**
- 2026-12-10: Albert approved removing the four fictional proof documents; all four were deleted and verified absent ([receipt](https://github.com/u2giants/theoracle/issues/768#issuecomment-7595962182)).
- 2026-12-09 ~2:30 PM EST and 2026-12-10 ~11:40 AM EST: Albert added Anthropic (Claude API) credit.
- 2026-12-09: Albert asked for Muse Ember 1.1 as a second grader.
- 2026-12-08: quality-before-price rule for any model seat ([repo guide](https://github.com/u2giants/theoracle/blob/main/AGENTS.md)).
- 2026-12-01: eval questions are approved per department; not needed here.

## 1. What this application is

The Oracle ([u2giants/theoracle](https://github.com/u2giants/theoracle)) is POP Creations' Company Map. It ingests company documents, meeting transcripts, email, Teams chats, and ClickUp records into Supabase Postgres (`cmap` schema) and answers staff questions with verbatim-quoted citations. Moving parts: Next.js web app on Vercel (`apps/web`), Python brain service on Coolify (`apps/brain`, service `oracle-brain`, app UUID `uge6pfm4qapktivto4981mtg`, image `ghcr.io/u2giants/theoracle-brain` pinned via `BRAIN_IMAGE_TAG`), and FalkorDB graph. Repository rules live in [AGENTS.md](https://github.com/u2giants/theoracle/blob/main/AGENTS.md).

## 2. What we set out to do, and why

Complete Phase 5 live answer quality proof for [issue #768](https://github.com/u2giants/theoracle/issues/768) starting from the [round-2 handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T1746Z-edge-dev4-claude-768-answer-quality-round2.md) and [1253 release-proof handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T1951Z-edge-dev4-codex-768-answer-proof.md). Acceptance bar (unchanged 2026-12-09 rubric): Codex (`gpt-6.2-sol`, medium effort) passes at least 7 of 8 matched questions across two runs with mean independently verified sentence support of at least 0.90 and no run-failing citation/collapse defect, stopping after at most two new failed rounds if fixes are needed. Round 3 was the first new failed round, so **one more failed round (round 4) remains allowed before stopping**.

## 3. Current state — what is true right now

- **Live brain image:** `57406938a2ba0f595b09996407c5e6d96643ffad` (released 7:04 PM EST 2026-12-10 by `#1298`/`#1297`, healthy, `draining: false`).
- **Fixtures & reports verified clean (6:10 PM EST 2026-12-10):** 0 fixture rows in `cmap.source`, 13 level-1 and 1 level-2 `cmap.community` reports at graph version 106 with 0 fixture references.
- **Round-3 live proof (on `c2ca7df3f55342c2be1e207e4a3d9cd8c3612de2`, 6:16–6:50 PM EST): FAIL** ([numbers-only comment](https://github.com/u2giants/theoracle/issues/768#issuecomment-7604817053)):
  - 28/28 responses succeeded (16 codex, 12 claude), 0 fixture citations; API `supported_share` mean `0.9839` (global `[1.0, 1.0]`, mean spread `0.0213`, max `0.10`).
  - Codex (`gpt-6.2-sol`, medium): run 1 `0/8` pass, `70.1%` mean independently verified support; run 2 `0/8` pass, `72.3%` mean independently verified support.
  - Muse Ember 1.1: `0/8` codex r1, `0/8` codex r2, `0/6` claude r1, `0/6` claude r2 (0 errors).
  - Loss table (40 expected-source slots per run): r1 `cited 19, not_retrieved 15, kept_not_cited 6, cut 0`; r2 `cited 20, not_retrieved 15, kept_not_cited 5, cut 0`.
- **Round-4 fixes merged & published (not yet released):** [PR #1305](https://github.com/u2giants/theoracle/pull/1305) merged to `main` as [186fd6ad](https://github.com/u2giants/theoracle/commit/186fd6ad4b6294c8400654fa0decacd9b99bc616). CI run [48679262733](https://github.com/u2giants/theoracle/actions/runs/48679262733) passed (`brain tests` 1,566+ passed, `company map browser test` passed) and `Build @oracle/web` passed. Brain image [48681592052](https://github.com/u2giants/theoracle/actions/runs/48681592052) built and published `ghcr.io/u2giants/theoracle-brain:186fd6ad4b6294c8400654fa0decacd9b99bc616`.
- **Modified files in #1305:** [answer.py](https://github.com/u2giants/theoracle/blob/186fd6ad4b6294c8400654fa0decacd9b99bc616/apps/brain/brain/answer/answer.py), [lexical.py](https://github.com/u2giants/theoracle/blob/186fd6ad4b6294c8400654fa0decacd9b99bc616/apps/brain/brain/answer/lexical.py), [function_assign.py](https://github.com/u2giants/theoracle/blob/186fd6ad4b6294c8400654fa0decacd9b99bc616/apps/brain/brain/function_assign.py), [answer_local.md](https://github.com/u2giants/theoracle/blob/186fd6ad4b6294c8400654fa0decacd9b99bc616/apps/brain/brain/prompts/answer_local.md), [answer_global.md](https://github.com/u2giants/theoracle/blob/186fd6ad4b6294c8400654fa0decacd9b99bc616/apps/brain/brain/prompts/answer_global.md), [support_check.md](https://github.com/u2giants/theoracle/blob/186fd6ad4b6294c8400654fa0decacd9b99bc616/apps/brain/brain/prompts/support_check.md), [support_rewrite.md](https://github.com/u2giants/theoracle/blob/186fd6ad4b6294c8400654fa0decacd9b99bc616/apps/brain/brain/prompts/support_rewrite.md), [test_citation_and_parallel_map.py](https://github.com/u2giants/theoracle/blob/186fd6ad4b6294c8400654fa0decacd9b99bc616/apps/brain/tests/test_citation_and_parallel_map.py), [test_answer.py](https://github.com/u2giants/theoracle/blob/186fd6ad4b6294c8400654fa0decacd9b99bc616/apps/brain/tests/test_answer.py), [test_item_journey.py](https://github.com/u2giants/theoracle/blob/186fd6ad4b6294c8400654fa0decacd9b99bc616/apps/brain/tests/test_item_journey.py), [test_contradictions.py](https://github.com/u2giants/theoracle/blob/186fd6ad4b6294c8400654fa0decacd9b99bc616/apps/brain/tests/test_contradictions.py), [test_global_citation_budget.py](https://github.com/u2giants/theoracle/blob/186fd6ad4b6294c8400654fa0decacd9b99bc616/apps/brain/tests/test_global_citation_budget.py).
- **Predecessor handoffs kept open:** Both the [round-2 handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T1746Z-edge-dev4-claude-768-answer-quality-round2.md) and the [1253 proof handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T1951Z-edge-dev4-codex-768-answer-proof.md) remain open until round 4 passes live.

## 4. Everything we tried that did NOT work

- **Round-3 live check on `c2ca7df3` (#1253/#1272):** Eliminated uncited-marker leaks (`0.9839` API support) and removed fixtures, yet failed Codex `0/8` because:
  1. `_verify_support` deleted 3–13 sentences per local answer into `Could not verify:` whenever short quotes missed part of a sentence or `glm-5.3-flash` failed rewrites, while still passing qualifier-dropped or misordered sentences.
  2. `_verify_support` discarded `_abstention` whenever any tangential cited sentence survived (`b1-29` lost its timing gap and next contact while citing an unrelated 1-week licensor SLA).
  3. `_global_answer` (`b1-22`) queried only `incomplete` community reports (5–9 findings each), retrieving 0 expected sources and scoring `1/9` and `2/8` independently verified sentences against original excerpts.
  4. `CHUNKS_UNRESTRICTED=10`, `LEXICAL_TOP_N=10`, `NAMED_DOC_SOURCES=5`, `routed[:3]`, and `executive-company-wide`-only scoping excluded expected SOPs (`b1-3`) and meeting transcripts (`b1-5`, `b1-8`).
- **Three 10-minute production drains for `186fd6ad` (7:27–7:58 PM EST) + 20-minute recheck (8:19 PM EST):** Drains dropped `running` from `4 -> 1`, `7 -> 1`, and `14 -> 3`, but never hit `running == 0` because an `intake_ingest`, a `resolve`, and a `communities` job (`5ffb3927`, started 7:48 PM EST, still at `826/4950` level-0 communities at 8:19 PM EST) remained actively running. Workers were restored (`draining: false`) after each drain and the `#768` release slot was freed ([comment](https://github.com/u2giants/theoracle/issues/768#issuecomment-7605947434)).
- **Note on private evidence tooling:** `loss-1253-protected.py` in the private `vps2` directory sets `PGDATABASE=$DBURL`, which `psql` rejects; use `loss.py` (`psql "$DBURL"`) instead.

## 5. Root causes and key findings

- **Answer quality fixes in [PR #1305](https://github.com/u2giants/theoracle/pull/1305):**
  1. `_global_passages` adds map-wide verbatim chunk retrieval and prompt-text verification to `_global_answer` and `_finalize_global` (`40%` context reserve when chunks exist; `PASSAGES`/`QUOTES` added to `answer_global.md`).
  2. `_local_answer`, `_global_answer`, and `_verify_support` preserve `_abstention` at the top of `answer_md` whenever `abstained` is true, and `answer_local.md` / `answer_global.md` / `support_check.md` / `support_rewrite.md` enforce complete qualifier-preserving quotes and reject unrelated timing citations.
  3. Retrieval widens `CHUNKS_UNRESTRICTED` `10 -> 25`, `LEXICAL_TOP_N` `10 -> 20`, `NAMED_DOC_SOURCES` `5 -> 10`, `NAMED_DOC_CHUNKS_PER_SOURCE` `2 -> 3`, `MAX_CHUNKS_PER_SOURCE_PRIMARY` `3 -> 4`, `SUPPORT_MAX_TOKENS` `400 -> 800`, routes up to 5 functions (`_route_functions`), and searches map-wide when routing confidence is low or only `executive-company-wide`.
- **Release blocker:** `communities` job `5ffb3927` (`826/4950` level-0 at 8:19 PM EST) and long `resolve` / `relations` / `intake_ingest` runs take 30–180+ minutes; under [docs/deployment.md](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md) (`running == 0` required), `release-1253-protected.sh` refuses to deploy until active jobs clear.

## 6. Exact next steps

1. **Check live worker jobs and claim the `#768` release slot** once `5ffb3927` (`communities`) and active `resolve`/`intake_ingest` jobs finish or clear in a bounded drain (`running == 0`). Post a signed `"Release slot claimed"` comment on [issue #768](https://github.com/u2giants/theoracle/issues/768).
   You'll know it worked when `GET /worker/drain` has `running == 0` under `draining: true`.
2. **Deploy `186fd6ad4b6294c8400654fa0decacd9b99bc616`** (or verified descendant on `main`) via `release-1253-protected.sh` on `vps2`, verify `/health` `ok: true, db: true`, verify container image tag equals the full SHA, and confirm `draining: false`. Release the `#768` slot or announce the live-eval window lock before running round 4.
   You'll know it worked when `docker ps` shows `186fd6ad4b6294c8400654fa0decacd9b99bc616` healthy and `GET /worker/drain` returns `draining: false`.
3. **Run round-4 smoke test + live evaluation + grading (`r4`):**
   - Run `run-1253-proof.sh smoke r4 <full-sha>` and verify success (`0` fixture citations).
   - Run `nohup bash run-1253-proof.sh answers r4 <full-sha>` (`codex` + `claude` twice = 28 answers). Release the live-eval window on `#768` once live answers finish.
   - Run `loss.py` (`TAG=r4`), generate `source-excerpts-r4.json` via `original-excerpts-1253.py`, run `ember.sh` (`r4`), and grade both `codex-r4-r1.json` and `codex-r4-r2.json` via `AI_CODEX_MODEL=gpt-6.2-sol ai-codex new` (with the unchanged 2026-12-09 rubric and the flowchart-supersession data note).
   You'll know it worked when Codex passes `>= 7/8` with mean independently verified support `>= 0.90` and no run-failing condition (or stop and report if round 4 fails, since round 4 is the 2nd allowed new failed round).
4. **Close out Phase 5 live proof:** Post signed numbers-only counts on `#768` (never post question, answer, or email text on GitHub), update Phase 5 STATUS + drift in [plan_context_layer_and_messy_stream_brain.md](https://github.com/u2giants/theoracle/blob/main/plan_context_layer_and_messy_stream_brain.md), and delete the three open Phase 5 answer-proof handoffs (`2026-12-10T1746Z-...-round2.md`, `2026-12-10T1951Z-...-proof.md`, and this file) under the successor rule once round 4 passes.

## 7. Constraints and gotchas in force

- Never post answer text, question text, or company email content on GitHub (numbers and IDs only; sign every GitHub post).
- Release one-at-a-time through `#768`, always confirm `draining: false`, wait for `running == 0` per [docs/deployment.md](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md), and never restart the brain during an active live eval.
- Supabase session pooler cap is 15 clients (brain holds 13); use at most 1 read-only connection and bounded queries.
- Report EST times from `vps2` (`TZ=America/New_York date`); `ssh vps2` occasionally drops with `websocket: bad handshake` — retry.
- Stop after at most 2 new failed eval rounds (round 3 failed; round 4 is the 2nd and final allowed new round before stopping).

## 8. Access and environment

- Private evidence directory and runner scripts live on `vps2` (`oracle-answer-quality-2026-12-09`), with `op` CLI and `psql`.
- Credentials live in 1Password vault `vibe_coding` (exact item references are recorded in the [round-2 handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T1746Z-edge-dev4-claude-768-answer-quality-round2.md) section 8; never echo values).

## 9. Open questions and risks

- **Remaining eval round budget (2026-12-10):** Round 3 was 1 of 2 allowed new failed rounds; if round 4 fails Codex `< 7/8` or `< 0.90` mean verified support, stop and report both sets of counts on `#768` without opening a round 5.
- **Eval data follow-ups (2026-12-10, pre-existing):** `apps/brain/eval/questions.b1.json` still names the superseded flowchart PNG (`1779386018838-Pop_Creations_Flow_12112025__1_.png`) rather than `"Core item process chart - full reading"`, and `b1-17`'s first expected point is disputed by the evidence.
- **Long `communities` job (2026-12-10 8:20 PM EST):** `5ffb3927` (`826/4950` level-0) may run another ~2+ hours; releasing `186fd6ad` at `running == 0` must wait until `communities` finishes or a clean idle window opens.
