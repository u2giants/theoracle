---
summary: "Steps and gates for low-cost Teams, ClickUp and email intake into the Company Map. Tracks issue 607."
kind: plan
status: open
read-when: working on bulk message intake (Teams chat, ClickUp, email) or on the cost of the extraction stages; read STATUS first
---

# Project-manager message intake — implementation plan

Written 2026-11-18, 3:05 PM EST, by Claude Code (edge-dev session `c9d36e3c`) for Albert Hazan.
Tracking issue: https://github.com/u2giants/theoracle/issues/607 (its checklist is the definition of done). Parent programme: #520.
Registered handoffs: [Oracle #607 Step 4.1 handoff after live pilot & Colab drain](HANDOFF.d/2026-11-23T2300Z-edge-dev-agy-oracle-607-664-live-proof-ready.md), superseded at live state by [Clean Company Map rebuild & restricted corrections UI](HANDOFF.d/2026-11-25T0136Z-edge-dev-agy-oracle-607-clean-map-and-corrections.md).
Sibling plan (different source, same staging idea — reuse, do not fold in): [plan_meeting_triage_pipeline.md](plan_meeting_triage_pipeline.md).
Cost analysis this plan is built on: [docs/company-map/scaledown-report-2026-11-18.md](docs/company-map/scaledown-report-2026-11-18.md).

**Who this is written for:** a lead session with no memory of the planning chat. Every step names files, behaviour and a gate. If a step forces you to invent a design, stop and record the gap in STATUS.

---

For workspace-wide ClickUp Docs, attachments, typed fields and remaining historical gaps, read the [ClickUp content recovery plan](plan_clickup_content_recovery.md) STATUS first.

## STATUS — read this first

Fresh session starts at: **the first row marked ⬜ open, in order.** Update this table in the PR that lands a step. A row is `✅ done` only when its evidence cell names an artifact a reader can open (test path, CI run id, commit SHA, or the exact command).

| Step | Title | State | Evidence / blocker | Updated (EST) |
|---|---|---|---|---|
| A | Access probes | ✅ done | ClickUp and Teams 200 (#607 opening comment). Email: owner granted `Mail.Read` (application) tenant-wide on 2026-11-18 (owner decision: the system will expand to everyone, so no two-mailbox restriction); mailbox read 200 for both managers (#607 comment 6998806988) | 2026-11-18 |
| 0.1 | Sizing script and cost forecast (no paid calls) | ✅ done | #607 comment 6993848642: 1,045 passages, $0.12–$0.80 forecast | 2026-11-18 |
| 1.1 | `cmap.intake_item` / `cmap.intake_thread` staging tables | ✅ done | PR #617 merged; schema test green in CI | 2026-11-18 |
| 1.2 | ClickUp collector | ✅ done | PR #620 merged; live dry run 160 items vs 160 in step 0.1 | 2026-11-18 |
| 1.3 | Teams chat collector | ✅ done | PR #622 merged; live dry run 12,864 kept vs 12,828 (0.3%), 956 threads vs 954 | 2026-11-18 |
| 1.4 | Free cleaning and thread assembly (drop-only) | ✅ done | `apps/brain/brain/intake/clean.py`; `tests/test_intake_clean.py` (drop-only property on every fixture, §9a rows for clean). Teams reader now stores the same converted text. Signature allowlist is passed in by the caller (private store) | 2026-11-18 |
| 1.5 | Thread relevance gate + triage summary (ScaleDown) | ✅ done — gate **not needed** | Probe `python -m brain.intake.gate --probe 200` on 226 cleaned threads (271 ScaleDown calls): predicted token share dropped 0.000 at 0.9 and 0.95 (1 of 226 threads), so the paid gate is not built; slicing and verdict rule kept in `brain/intake/gate.py` (`tests/test_intake_gate.py`). ScaleDown summarize returns 403 (not on the account): `summary` stays null. Admin listing `GET /intake/threads` (`tests/test_intake_api.py`) | 2026-11-19 |
| 1.6 | Kept thread becomes a `cmap.source` (record date, no date call) | ✅ done (live ingest waits for the pilot) | `apps/brain/brain/intake/ingest.py`, `sql/038_intake_sources.sql`, `read_message_thread` packing in `brain/read/transcript.py`; `tests/test_intake_ingest.py` (round trip, packing, date with no model call, re-ingest versions, spend cap). Job `intake_ingest` + hourly sweep, off unless `BRAIN_INTAKE_ENABLED`. Drift: no `intake_collect`/`intake_gate` jobs; collection stays a command for the pilot (gate not needed, 1.5) | 2026-11-19 |
| 2.1 | Gold sample from real threads (private store) | ✅ done | [#607 sandbox verification](https://github.com/u2giants/theoracle/issues/607#issuecomment-7024467855). Private reference and verified manifest cover 30 scoring threads, 1,920 lead decisions, 384 independent checks, all 182 disagreements settled, and 1,006 flagged quotes reviewed separately. The frozen 120-thread scoring reserve stays available if later confidence bounds require it. | 2026-11-19 |
| 2.2 | Flat-extraction bake-off on message-shaped text | ✅ done | [Private sandbox comparison, aggregate results](docs/verification/2026-11-19-pm-intake-flat-extraction.md). GLM found 316 of 328 verified mentions. The best ScaleDown run found 202 and needed 307 to pass. Retain GLM. | 2026-11-19 |
| 2.3 | Relations bake-off across the four candidates | ✅ done | Scorer in `apps/brain/brain/intake/bakeoff.py` (`tests/test_intake_bakeoff.py`); dedicated `relations_messages` seat + three-pass `GPT-6 Luna` (`openai/gpt-6-luna`, medium effort: `prompts/relations_messages.md` → `relations_messages_audit.md` → `relations_messages_gate.md` + `_sanitize_message_payload` in `brain/extract/relations.py`, `sql/040_message_relations_seat.sql`; `668/668` `pytest` green). [Step 2.3 qualification proof](docs/verification/2026-11-22-pm-intake-luna-v7-qualification.md): on 30 frozen Step 2.1 gold threads (`stage4-heldout30-v7-qualification.json` `7d1c7078...`, full 3-of-3 non-author audit `a219f4e3...`), `100.00%` quote validation (`LB 100.00% >= 98%`), `97.45%–98.47%` correctness (`LB 95.57%–97.40% >= 95%`), and `94.23%–96.15%` Step 2.1 lead source-first recall (`LB 90.48%–94.12% >= 90%`); across all 350 held-out threads (`stage4-heldout350-w3000-qualification.json` `7936a13d...`), `0/350` first-attempt truncations (`UB 0.78% <= 1.00%`), `100.00%` quote validation (`3,840` unique relations), `$1.3611/1,000` standard 400-token passages in OpenAI native batch (`$1.18` across 350 threads / `~$11.37` for all 3,373 staged PM threads); 15-question `brain/eval` end-to-end check (`stage4-15q-e2e-eval.json` `cf415277...`): `0.7118` `mean_score` vs `0.6361` on `relations.md` (`+0.0757`) and `0.6040` on Step 2.1 pool (`+0.1078`). Prior single-pass diagnostics: [initial proof](docs/verification/2026-11-21-pm-intake-step-2-3-qualification.md), [addendum](docs/verification/2026-11-21-pm-intake-tuning-and-frontier-check.md). | 2026-11-22 |
| 2.4 | Batch + cached-prefix sending path | ✅ done | `apps/brain/brain/llm_batch.py`, `apps/brain/brain/llm.py` (`openai-api/*` direct provider + parameter gate), `apps/brain/brain/extract/relations.py` (`message_windows`, 3-round `_run_message_batch`, `_claim_sibling_message_jobs` coalescing up to 100 queued message jobs, sync OpenRouter fallback when `OPENAI_API_KEY` unset); `tests/test_llm_batch.py` + `tests/test_llm.py` (`uv run pytest tests/test_llm_batch.py tests/test_llm.py`, incl. §9a `test_result_id_mismatch_rejected`, expiry, `<=30m` guard, `service_tier="flex"` tail salvage). [Steps 2.4 & 2.5 proof](docs/verification/2026-11-22-pm-intake-step-2-4-and-2-5-proof.md): `live-100-passages-report.json` (`3f4e5ad2...`) ran `100` live `w3000` windows (`0` truncations, `6.66%` overall cache-hit share; templates `< 1,024` fixed tokens so prompt text stays byte-identical to step 2.3) at **`$0.2422` actual vs `$0.2594` step 2.3 turn-packed window forecast (`-6.61%`, within 10% gate PASS; `$2.4221/1,000` `w3000` windows)**, `99.41%` raw quote match, and fixed Pass 1->3 `_merge_message_new_mentions` + `Artifact` normalization in `relations.py`. | 2026-11-22 |
| 2.5 | Business-area sorting with ScaleDown classify (test, adopt if it passes) | ✅ done | `apps/brain/brain/function_assign.py` (ScaleDown `/classify` path behind `BRAIN_SCALEDOWN_FUNCTION_ASSIGN_ENABLED=false` + default `message_function_model` routing `origin IS NOT NULL` sources to `relations_messages` / `openai/gpt-6-luna`), `tests/test_functions.py` (`test_scaledown_labels_built_from_function_table`, `test_scaledown_scores_become_weights_top_three`, `test_scaledown_failure_falls_back_to_model`, `test_priors_still_apply_on_scaledown_path`), and `tests/test_answer.py::test_scoped_answer_excludes_other_functions` green. [Steps 2.4 & 2.5 proof](docs/verification/2026-11-22-pm-intake-step-2-4-and-2-5-proof.md) (`step25-bakeoff-report.json` `f7cac731...`): calibrated on `tuning_50` (`threshold=0.10`, `reasoning=false`), ScaleDown missed held-out gates (`86.11%` main right / `77.78%` LB `< 90%`; `72.86%` recall / `66.18%` LB `< 85%`; `23.88%` wrong picks / `30.43%` UB `> 10%`); seated `openai/gpt-6-luna` per step 2.5 rule (`8.47%` wrong picks vs `17.39%` on GLM, `$0.1966 -> $0.1704/1,000` passages sync / `$0.0852/1,000` batch; 15-question `brain/eval` `step25-15q-e2e-eval.json` `ddfa31ab...`: `0.7163` vs `0.7118` step 2.3 baseline, `+0.0045`, zero drop). | 2026-11-22 |
| 3.1 | Pilot: two weeks of data end to end, measured cost | ✅ done | [Pilot & Colab drain proof](docs/verification/2026-11-22-pm-intake-pilot-and-colab-drain-proof.md), PRs [#686](https://github.com/u2giants/theoracle/pull/686), [#687](https://github.com/u2giants/theoracle/pull/687), [#689](https://github.com/u2giants/theoracle/pull/689), [#691](https://github.com/u2giants/theoracle/pull/691) (`95e5e839`): `812` kept 14d sources (`6` ClickUp, `127` Teams chat, `679` email; `3,699` chunks, `5` skipped at `0.8`; `159` dropped by rule, `20/20` random dropped-thread audit `seed=60731` = `0` durable process loss), `16,286` validated relations (`98.79%` quote validation, `2` truncations, `0` frontier calls), completed through `recommend` (`graph_version = 51`), **`$4.79` steady-state (`< $5.00` cap; `$5.08` raw incl. pre-[#687](https://github.com/u2giants/theoracle/pull/687) flat calls; `$0.0059` steady-state per kept thread; `~$302.36/mo` 30d & `~$870.26` 90d `56`-employee linear upper bound; `~$23.13` for remaining `2,672` staged 90d PM threads)**. Step 4.1 awaits owner post-pilot `L1` confirmation ([handoff](HANDOFF.d/2026-11-23T2300Z-edge-dev-agy-oracle-607-664-live-proof-ready.md)). | 2026-11-22 |
| 3.1a | Ilona’s private question comparison pilot | ✅ done | [Pilot & Colab drain proof](docs/verification/2026-11-22-pm-intake-pilot-and-colab-drain-proof.md), prior [offline receipt](https://github.com/u2giants/theoracle/issues/607#issuecomment-7019294549): `1,009/1,009` `ilona-607-v1:` sources ingested & verified through `recommend` (`18,903` live relations, `graph_version = 52`, `interviews_paused = true`, `0` messages sent); captured `1203` vetted live Brain questions vs `102` baseline (`263` refined overlap, `940` novel gap questions; private comparison SHA-256 `8a56a26de6b0a6d3...`). ClickUp archived actor-level change-history endpoint remains denied upstream (tasks + paginated comments ingested). | 2026-11-23 |
| 4.1 | Full-window run + live proof | ✅ done | [Step 4.1 proof](docs/verification/2026-11-23-pm-and-licensing-step41-proof.md), PRs [#693](https://github.com/u2giants/theoracle/pull/693), [#695](https://github.com/u2giants/theoracle/pull/695), [#699](https://github.com/u2giants/theoracle/pull/699), [#701](https://github.com/u2giants/theoracle/pull/701), [#702](https://github.com/u2giants/theoracle/pull/702), [#706](https://github.com/u2giants/theoracle/pull/706), [#707](https://github.com/u2giants/theoracle/pull/707), [#711](https://github.com/u2giants/theoracle/pull/711), [#716](https://github.com/u2giants/theoracle/pull/716) (`9492fef3`): after Step 4.1 ingest (`5,808` sources), Phase 1 4-way gate (`intake_gate` / `openai/gpt-6-luna`, process-vs-everyday-transaction razor) re-filtered all existing staged + legacy threads (`1,996` map-eligible business-process threads + `79` docs; `4,976` `rag_only`; `610` dropped; `52,116` map-eligible entities), rebuilt clean Company Map (`graph_version = 58`, later `59` with Jessica's authoritative walkthrough), and shipped restricted text-correction page (`/map/corrections`). Owner confirmed map review and approved unpausing `BRAIN_INTAKE_ENABLED=true` on 2026-11-25 (`#607` & `#664` live proof signed off). | 2026-11-25 |
| 5.1 | Email collector | ✅ done | PR #633; live dry run 10,454 read, 9,927 kept, 3,146 threads; after cleaning 2,640 threads, ~20,535 passages (#607 comment 6999532003). Email is ~20x the other two: run the 1.5 probe on email too | 2026-11-18 |

**Owner ruling, 2026-11-23 9:47 AM EST (verbatim):** *"keeping exact word-for-word quotes at $0.0059 per thread. ingest Jessica Cortazar's 90 day activity and go back to Oct 1 for carlos. Also, add 90 days of Laura Arevalo. She is Ilona's counterpart and without her you only have half the picture of the licensing department."* L1 stays locked permanently for message intake, Carlos's backfill floor is October 1, 2026, and Laura Arevalo's 90-day ClickUp, Teams chat, and email activity is added alongside Ilona Kereki to complete Licensing coverage.

**Owner ruling, 2026-11-19 8:18 AM EST (verbatim):** *"ok, keep exact words through the pilot"*. Asked whether to drop the verbatim-quote rule and extract from ScaleDown summaries to save cost; L1 stays through step 3.1, then the owner decides from the pilot's measured cost. Step 3.1 must report cost per kept thread and a projection for all employees.

**Drift, 2026-11-24 (Phase 1 intake filter, retroactive cleanup, clean rebuild `gv=58`, & restricted corrections UI):** (1) Following owner pause + 15-case calibration + routine single-SKU licensor rejection ruling, PR [#699](https://github.com/u2giants/theoracle/pull/699) (`759f2480`) and PR [#701](https://github.com/u2giants/theoracle/pull/701) (`d0c7b00c`) added `cmap.source.ingest_tier` / `map_eligible`, `cmap.intake_thread.tier`, the `intake_gate` seat (`openai/gpt-6-luna`), and the business-process vs. everyday-execution prompt (`prompts/intake_gate.md`). All `7,487` staged threads plus `147` untiered legacy message sources and `91` `dropped:marketing` remnants were reclassified/cleaned: `1,996` message threads (`1,342` email, `608` Teams, `46` ClickUp) + `79` uploaded docs remain `full`/`map_eligible=true`; `4,976` everyday operational threads are `rag_only`/`map_eligible=false`; `610` marketing/spam/irrelevant threads (`462`+`91` email, `57` Teams) were purged; `52,116` active map-eligible entities remain. (2) PRs [#702](https://github.com/u2giants/theoracle/pull/702) (`023e1234`), [#706](https://github.com/u2giants/theoracle/pull/706) (`b6128e63`), [#707](https://github.com/u2giants/theoracle/pull/707) (`03ea4f47`), and [#711](https://github.com/u2giants/theoracle/pull/711) (`6f23f297`) eliminated $O(K^2)$ Leiden folding loops, N+1 `_content_hash` SQL queries, serial L0 `_quote_rows`/`_fit` bottlenecks, and per-cluster `vet_questions` round trips (`communities.py`), enabling full `graph_version = 58` completion (`4,287` L0 `0` failed, `13` L1, `1` L2 `incomplete = false`). Note: `8` large L1 departments (`156`–`1,014` L0 children) set `incomplete = true` purely because group summary + alias lists exceed `MAX_CONTEXT_TOKENS` after 4 reduce rounds; live `/map/company` and `/communities?level=1` prose is clean. (3) PR [#716](https://github.com/u2giants/theoracle/pull/716) (`9492fef3`, live on Coolify & Vercel) added `/map/corrections` and `can_correct` permissions seeded for the 7 owner-named reviewers (plus admins), with admin apply-to-map (`kind='text'`, `full`, `map_eligible=true`). Runtime state: `BRAIN_INTAKE_ENABLED=false` (awaiting owner confirmation after map inspection), `BRAIN_MAX_FRONTIER_CALLS_PER_JOB=3000`, `BRAIN_INTERVIEW_ENABLED=false`.

**Drift, 2026-11-22 (end-of-Phase-3 review through 5.1):** (1) In live production, `flat._post_chat` initially omitted `reasoning={"effort": "low", "exclude": True}` and `response_format={"type": "json_object"}`, causing `z-ai/glm-5.3-flash` on OpenRouter to emit ~10.6k hidden reasoning tokens/chunk (`~$0.0027`/chunk); PR [#687](https://github.com/u2giants/theoracle/pull/687) restored Step 2.2's `~2,820` total tokens/call (`~$0.00015`/call). (2) PR [#689](https://github.com/u2giants/theoracle/pull/689) (`84149e0d`) guarded widened `CHECK` constraints across `sql/024`, `025`, `032`, `038`, and `040` so container startup `migrate()` never narrows `source_date_origin_check` once `'message_record'` rows exist, and hardened `llm_batch._post_flex_response` + `extract/relations.py` unsettled sibling-job requeue; PR [#691](https://github.com/u2giants/theoracle/pull/691) (`95e5e839`) moved FalkorDB `Entity` index creation ahead of node/edge Cypher batches in `project.py` and bounded `/health` ping socket timeouts. (3) Reciprocal check of Step `4.1` and `5.1`: Step `5.1` is complete, Ilona's `1,009` `ilona-607-v1:` threads now have `source_id IS NOT NULL` so unprefixed Step `4.1` `ingest` skips them automatically, and Step `4.1`'s remaining `2,672` staged 90-day PM threads project to `~$23.13` (`BRAIN_INTAKE_MAX_USD=25.00` gives ample headroom once the owner confirms Checkpoint 1 on `L1`).

**Drift, 2026-11-22 (end-of-Phase-2 review through 5.1):** (1) OpenAI `/v1/batches` completes ~80–85% of `gpt-6-luna` `/v1/responses` items in ~90s but can hold tail items for hours (`20,424s` observed) and keeps `output_file_id` null during `cancelling` (~3–5m until `cancelled`); `llm_batch.py` bounds polling to `<= 30m`, cancels stalled tails after `180s` with `300s` harvest grace, and completes unstarted tail items via `/v1/responses` `service_tier="flex"` at the identical 50% batch list rate (`$0.05/1M` in, `$0.005/1M` cached, `$0.25/1M` out). All three `relations_messages*.md` templates have `< 1,024` fixed tokens (`3,857`, `2,947`, `2,556` chars), below OpenAI's automatic prefix-cache threshold, so prompt text remains byte-identical to Step 2.3. (2) ScaleDown `/classify` cannot share a softmax call with `flat.classify_body` without diluting `CHATTER_SKIP_SCORE = 0.8`, and standalone `/classify` missed Step 2.5's held-out gates (`23.88%` wrong picks); message `function_assign` routes to `openai/gpt-6-luna` (`$0.1704/1k` sync / `$0.0852/1k` batch vs `$0.1966/1k` prior GLM, `0.7163` 15-question `brain/eval`). (3) Reciprocal review of Steps `3.1–5.1`: added `--days` and 3-pass `estimated_usd_per_passage` (`$0.0018` batch / `$0.0032` sync) to `brain/intake/ingest.py` so Step 3.1's 14-day pilot never drains 90-day-old staged threads (`ORDER BY started_at ASC`) or collides with Ilona's prefixed `3.1a` cohort (`#677`), and corrected the admin seat route in the Phase 3 handoff to `PUT /models/relations_messages`.

**Drift, 2026-11-22 (end-of-step-2.3 review through 5.1):** (1) Three-pass `GPT-6 Luna` (`relations_messages`) cleared all four Step 2.3 quality gates across the 30 gold and 350 held-out threads plus the 15-question `brain/eval` end-to-end check (`0.7118` vs `0.6361` on `relations.md` and `0.6040` on Step 2.1 pool) without frontier models (`L9`) or Colab runtime dependency (`#664` remains optional offload, with `tuning50_sft_input.jsonl` sealed in the sandbox). OpenAI's `/v1/fine_tuning/jobs` returned `HTTP 403` (*"winding down the fine-tuning platform"*), so do not build an OpenAI cloud fine-tuning path. (2) Step 2.4 (`llm_batch.py`) should batch Pass 1 across all pending windows, then Pass 2, then Pass 3 (`<= 25` candidate claims per Pass 3 item, `max_output_tokens = 16000`), keeping turns intact up to `12,000` characters (`3,000` tokens) and splitting only `> 12,000`-character mega-emails on turn/paragraph boundaries (`<= 8,000` characters); if Step 2.4 reorders `relations_messages*.md` to put fixed text above `CONTEXT`/`PASSAGE` for prefix caching, re-verify the `initial_30` gates first (`message_relations_prompt_hash()` hashes all three prompt files). (3) Steps 2.5, 3.1, 3.1a, 4.1, and 5.1 assumptions hold unchanged; production (`BRAIN_INTAKE_ENABLED`, `BRAIN_MESSAGE_RELATIONS_MODEL`, `#518`) remains untouched until Step 3.1.

**Drift, 2026-11-21 (end-of-phase review through 5.1):** (1) Step 2.3 exhausted all four zero-shot L8 candidates, provider batch routes, all four registered call-shape variants (`a`–`d`), and L8 failure-only fallbacks under the pinned `prompts/relations.md` prompt; primary failure mode is scope/type overstatement (`39.1%` narrowed in step 2.1 gold) rather than quote matching (`Luna batch → Haiku batch` reaches `100%` quote validation at `$0.571/1,000` but `92.61%` best-case correctness LB). Companion plan [`plan_colab_gpu_offload.md`](plan_colab_gpu_offload.md) (`#664`, steps 1.3–2.2) tests open-weight vLLM and QLoRA adapters trained on the 50 tuning threads against `bakeoff.py`'s unchanged gates. (2) OpenRouter's ZDR endpoint list retired `z-ai/fp8` for `z-ai/glm-5.3-flash`; verified active ZDR US/FP8 tags are `fireworks/us` (`$0.225/$0.75` per 1M) and `parasail/fp8` / `baseten/fp8` (`$0.15/$0.50` per 1M) — reverify model availability before step 2.4/3.1. (3) Steps 2.4, 2.5's 15-question check, 3.1, and 4.1 remain gated on a passing 2.3 route; step 3.1a's private Brain-generated question comparison and step 5.1's email collector status are unchanged.

**Drift, 2026-11-19 (owner idea, measured):** owner suggested keeping only the last email of a same-subject chain. Measured on 100 chains: only 40% of earlier messages sit fully inside the last one, so keeping only the last would lose evidence. Done instead, drop-only: inside a same-subject chain each long line (30+ characters) is kept only where it first appeared (`clean.subject_chain`), plus Spanish reply headers and the two managers' signature blocks (private allowlist, `BRAIN_INTAKE_SIGNATURES_FILE`). Email went from about 7.6M to 2.8M tokens; all three sources are now stored and cleaned in staging (3,373 pending threads).

**Owner rulings, 2026-11-18 (second message, verbatim):** *"the oracle should read carlos' and jess' mailboxes, teams accounts (private and group chats) and our clickup."* and *"we can't afford frontier models"*. Recorded as L9 and L10; the method (ScaleDown first, then the four named models) is unchanged.
**Second opinion (2026-11-18, Muse Spark): "sound with changes".** Each point was checked against the code and folded in the same day: thread rendering and passage packing (1.6); the date call is not a saving (§6); the thread gate is conditional and calibrated (1.5); short threads are never merged and signatures are removed only by exact match (1.4); larger, unbiased gold with confidence bounds and a judge that is not a candidate (2.1, 2.3); call-shape variants and an end-to-end check (2.3); seat mechanics (2.3); caching measured before built (2.4). One point not taken as stated: HTML-to-text stays, as format conversion with the original kept (1.4).

**Decisions by Albert that bind this plan (2026-11-18, from his chat, verbatim):**
- The problem: *"it's hard to test if the Oracle system is working because we don't have enough good data in the brain for it to ask employees relevant questions for us to judge its judgement."*
- The scope and method: *"probably the project managers: Jessica and Carlos. emails, teams messages and clickup data will be a LOT (very expensive with an LLM). we need to use first scaledown.ai extract and/or scaledown.ai summarize (use /slm-agent:evaluate Skill). then use gtp-6-Luna medium batch and/or Haiku 5.5 medium batch or GLM 5.3 flash or deepseek 4.1 flash to further process. the processing must be designed to do an impeccable job with the least amount of cost for perfect performance."* (his spelling preserved; "gtp-6-Luna" = gpt-6-luna.)
- Earlier, still binding (2026-11-16): *"we need to collect WAY more information"*.

---

## 1. The ultimate goal

Today the brain knows too little about any one part of the company for anyone to judge whether the questions it asks employees are smart. **When this work is done, the brain holds a deep, evidence-backed picture of how the project-management function actually runs — who hands what to whom, what stalls, which rules people really follow — built from the two project managers' real Teams messages, ClickUp records and authorized email. Albert can then read the questions The Oracle asks those two people and judge its judgement.**

Two conditions come with it, in this order: (1) the picture must be as good as the best model would produce — every fact still carries a verbatim quote and its source; (2) subject to that, the run must cost as little as possible.

**If a step in this plan conflicts with that goal, the goal wins. Stop, write the conflict into STATUS, and propose the correction.** In particular: never trade a quality gate for a lower bill; never store a summary or paraphrase as evidence; never make a paid call before the forecast in step 0.1 exists.

## 2. What this application is

**The Oracle** is POP Creations' evidence-backed company adviser. It reads company sources, builds a **Company Map** (who does what, how work flows, where hand-offs break), answers questions with sources shown, and interviews employees over Teams to fill gaps.

- Repository: https://github.com/u2giants/theoracle — **PUBLIC**. Never commit message content, names beyond what this plan already holds, mailbox addresses, tenant or app ids, LAN addresses or secrets. Fixtures are synthetic.
- `apps/brain` — Python brain: FastAPI API plus a job worker, deployed on Coolify. Postgres (Supabase) schema `cmap`; FalkorDB graph.
- `apps/web` — Next.js site on Vercel.
- Pipeline per source: `read_source → classify_extract (flat) → relations → resolve → project → process_pass → contradictions → function_assign → communities → recommend`. Job kinds and handlers: `apps/brain/brain/worker.py:37-54`.
- Models are never named in code. Each stage reads its **seat** from `cmap.model_seat` through `apps/brain/brain/seats.py:96` (`stage_model`). All chat calls go through OpenRouter via `brain/llm.py` (`post_chat_with_rescue`). ScaleDown (a provider of small task-specific models: classify, extract, compress, summarize) is called directly over HTTP from `apps/brain/brain/extract/flat.py:227`.

## 3. What triggered this work

Owner's words in the STATUS block. The interview bot is off (#518) and the map is thin; judging the bot needs one function known in depth. The owner chose the project managers and set the cost method.

## 4. Scope

**In:** collecting the two managers' Teams chats and ClickUp records for a time window; free cleaning; a cheap relevance gate; making kept threads ordinary sources; choosing the cheapest passing models for the two per-passage stages on this kind of text; a batch sending path; a measured pilot; the full run.

**NOT in this plan:**
- Email collection outside the approved scope in L10. Step 5.1 covers the authorized mailboxes.
- Teams **channel** posts (needs a different permission; chats only).
- Additional employees beyond the two managers and the separate Ilona Kereki comparison authorized on 2026-11-19. Keep the project-manager evaluation sample and rollout unchanged.
- Turning the interview bot on (#518) or changing interview logic.
- A review page on the website. Dropped and kept threads are listed by an admin API only (step 1.5).
- Changing model seats for documents or meetings. New seats apply to message-shaped sources only unless a separate bake-off says otherwise.
- Meeting transcripts ([plan_meeting_triage_pipeline.md](plan_meeting_triage_pipeline.md)).

## 5. Current state of the code

- **Intake is implemented** for ClickUp, Teams chat and approved email. See STATUS for the merged collectors, free cleaning and scoped ingest. The hourly intake sweep requires explicit enablement and remains outside the sandbox evaluation.
- **Passage classification** already runs on ScaleDown: `flat.py:54` (`CLASSIFY_LABELS`), `:213` (`classify_body`), `:382` (`is_chatter`, skip at `CHATTER_SKIP_SCORE = 0.8`, `:51`).
- **Flat extraction** uses the seated model when one is selected. Step 2.2 verified GLM-5.3 Flash as the message baseline. Both ScaleDown Extract configurations failed the recall gate. See the STATUS verification.
- **Relations** — the cost centre — is one chat call per non-chatter passage: `apps/brain/brain/extract/relations.py:224` (`_post_chat`), `:431` (`_call_model`), `:839` (`handle_relations`). Windows: transcripts use `exchange_windows` (`brain/read/transcript.py:317`), everything else the anchor plus previous passages (`relations.py:193`). Every relation must carry a quote found verbatim in stored text (`:259` `find_quote`, `:293` `validate_response`).
- **Source date** costs one model call per source for documents without metadata (`document_text_date` in `brain/read/dates.py`); transcripts skip it (`:293`).
- **Transcript reader** parses JSON turns with speaker, text and time or plain speaker lines without timestamps. The message reader packs consecutive turns for sources with a message origin. Other transcripts retain speaker-run packing.
- `cmap.source.kind` is constrained to `pdf, docx, xlsx, pptx, text, image, transcript` (`apps/brain/brain/sql/001*.sql:6`).
- **No production batch path.** The existing pipeline calls OpenRouter synchronously. The private benchmark also ran direct standard and provider batch requests for comparison. [Benchmark receipt](https://github.com/u2giants/theoracle/issues/607#issuecomment-7048075191)
- Live seats on 2026-11-18: flat `z-ai/glm-5.3-flash`; relations `meta/muse-spark-1.3-contributor`; resolve, reports, recommend, grade `openai/gpt-6-luna`; answer `anthropic/claude-haiku-5.5`. Read the table, do not trust this line.
- Steps 2.1 and 2.2 are complete in the private sandbox. Both Luna batches are reconciled. The expanded 350-thread sample is frozen and verified. Step 2.3 remains open for calibrated review and candidate runs on the added threads. The qualified relations model, batching, business-area sorting and later live rollout remain open.

## 6. Key findings

1. **The bill is driven by calls per passage, twice** (flat, relations), plus one date call per source. Message data multiplies sources and passages, so the only large savings are (a) never sending a passage, (b) a cheaper model per passage, (c) a cheaper price for the same call.
2. **Most message text is not about how the company works.** Greetings, scheduling, "ok thanks", quoted reply chains, signatures, notifications. All of that can be removed for free or for a fraction of a cent before any chat model sees it.
3. **Each record already has its date,** so the source date is exact. (No saving: transcript sources already skip the date model call, `dates.py:293`.)
3a. **Chat is the worst shape for the current chunker.** One passage per speaker run (`transcript.py:280`) turns a back-and-forth chat into many tiny passages, each paying two model calls. Packing messages into full passages is the largest single saving in this plan.
4. **ClickUp is mostly structured.** Assignee, status, list, due date, dependencies are fields, not prose. They need formatting, not a model.
5. **Access (probed 2026-11-18, counts only):** ClickUp API key works and both managers are in the 48-member workspace. The Entra app already holds `ChatMessage.Read.All`, `Chat.ReadWrite.All`, `User.Read.All`; chat listing (41+ and 50+ chats on the first page, more pages exist) and message reads return 200. The initial mail read returned 403. The later permission and successful collector probes are recorded in STATUS.
6. **ScaleDown summarize is a private preview** per the report. It may not be enabled on the account; step 1.5 probes it and has a fallback.
7. The ScaleDown plugin's own tool server failed to start in the planning session (package-cache error on that machine). The report was produced by running the already-installed copy of the same tool. Not a repo problem; noted so nobody hunts for it.

## 7. Approaches considered and REJECTED

| Rejected | Why |
|---|---|
| Summarise every thread with a small model and extract from the summaries | Breaks the locked evidence rule: a quote must exist verbatim in stored text. Summaries are for triage lists only. |
| Compress passages (ScaleDown compress) before relations | Same rule — compression rewrites text, and relation quotes would stop matching. Compress is already used only for answer context. |
| Send everything to the current relations seat | Correct but the most expensive option by a wide margin; the owner ruled it out. |
| Pick the cheapest model up front | Violates the bake-off method in [docs/company-map/model-stage-job-brief.md](docs/company-map/model-stage-job-brief.md): quality gates first, cost is the tiebreaker. |
| Replace relations with ScaleDown extract | Relation typing across neighbouring passages is multi-step reasoning; two earlier analyses (2026-10-27, 2026-11-03) kept it on a chat model. |
| One source per message | Explodes source count, destroys the conversational context relations need. Threads are the unit. |
| New `kind` values per system in `cmap.source` | Forces changes through every `kind` switch in the reader. Kept threads are stored as `transcript` with a separate `origin` column. |
| Assume a batch route through OpenRouter | Earlier planning favored the providers' own batch interfaces. A later pinned OpenRouter Luna submission was accepted in the sandbox. The pinned Luna batch completed in the sandbox at $0.574 per 1,000 passages including one retry. It missed the quality gates. Batch eligibility, economics and failure handling still need validation for any eventual winner. |

## 8. Design decisions

**Locked (do not relitigate):**
- L1. Evidence is verbatim. Cleaning is **drop-only** (whole lines or whole messages removed, never reworded).
- L2. A thread is dropped by the gate only when **every** slice clears a threshold that is calibrated on real message slices and is never below 0.9; anything less certain is kept. The per-passage skip at 0.8 (`flat.py:51`) stays as is.
- L3. Dropped threads stay in staging with their verdict. Nothing disappears silently.
- L4. No model id in code. New choices are seats in `cmap.model_seat`.
- L5. Quality gates before cost; grader fixed for the whole bake-off.
- L6. No paid call before the step 0.1 forecast is on the issue, and every run has a hard spend cap.
- L7. Raw message content lives only in the private database and private test store, never in the repo, issues, PRs or logs.
- L8. The four candidates for relations are the owner's list: gpt-6-luna (medium effort, batch), claude-haiku-5.5 (medium, batch), glm-5.3-flash, deepseek-4.1-flash.
- L9. **No frontier model anywhere in this pipeline** (owner, 2026-11-18: *"we can't afford frontier models"*). ScaleDown first, then only the four models in L8 — for extraction, relations, retries, gold-building, and judging. If the seated flat, relations or grade model is a frontier model, message sources must not use it; say so on #607 and seat a candidate instead. Where this plan says "reference", read "the lead-judged gold".
- L10. Sources in scope (owner, 2026-11-18): both project managers' mailboxes, their Teams chats (one-to-one and group), and the company ClickUp.

**Open (implementer's judgment, criteria given):**
- O1. Time window. Default **the last 90 days**; the pilot uses the last 14. Widen only if the 90-day map is still thin.
- O2. Conversation split for Teams chats: default a new thread after a 4-hour silence. Tune in step 1.4 on real data so threads are neither single lines nor whole weeks.
- O3. Whether ScaleDown extract or the seated flat model wins on message text — decided by step 2.2.
- O4. **Settled 2026-11-18 by the owner: one-to-one and group chats are both included** (moved to L10). Also settled the same day: the reading is not announced to the two managers.

**The pipeline, end to end:**

```
collect (free) -> clean + assemble threads (free) -> gate each thread (ScaleDown classify)
   -> [dropped: stays in staging with verdict]
   -> kept: 2-sentence triage summary (ScaleDown summarize, never evidence)
   -> stored as a transcript-kind source, date taken from the records
   -> flat extraction (winner of 2.2) -> relations (winner of 2.3, batched, cached prefix)
   -> failed validations retried once on the next-cheapest passing candidate (never a frontier model, L9) -> rest of the normal pipeline
```

Cost levers in order of size: fewer, fuller passages (packing short messages, step 1.6); drop before paying (cleaning, the existing 0.8 skip, and the thread gate if it earns its keep); fewer calls per passage (step 2.3 variants); cheapest passing model per passage; batch price; escalate only failures. Not a lever: the date call (transcript sources never make one).

## 9. The plan

### Phase 0 — know the size before spending

**0.1 Sizing script and forecast.** `lead-only` (reads private data; sets the budget).
- Add `apps/brain/brain/intake/sizing.py` with `python -m brain.intake.sizing --days 90`. It pages ClickUp and Graph for the two managers, counts records, threads (using the step 1.4 rules, imported once they exist; until then message counts) and tokens (`brain/read/chunk.py:35` `count_tokens`), and prints counts only — never text.
- Resolve the two people at run time from `cmap` directory rows by first name plus the project-manager title; fail loudly if either match is not exactly one.
- Output: a table of records / threads / tokens per system, the share removed by each free rule, and a cost forecast per candidate using current list prices fetched from OpenRouter's models endpoint and the providers' batch price pages (look these up; do not use remembered prices).
- Gate: the forecast is posted as counts and dollars on #607; a `BRAIN_INTAKE_MAX_USD` setting exists in `brain/config.py` and the pilot refuses to start without it.

### Phase 1 — collect and clean for free

**1.1 Staging tables.** `lead-only` (schema).
- New idempotent `apps/brain/brain/sql/0NN_intake.sql` (take the next free number at the time; check `ls apps/brain/brain/sql` and open PRs).
- `cmap.intake_item`: `id`, `origin` (`clickup` | `teams_chat` | `email`), `external_id`, `thread_key`, `author_ref`, `sent_at timestamptz`, `body_text`, `raw jsonb`, `content_hash`, `drop_reason text null`, `collected_at`; unique `(origin, external_id)`.
- `cmap.intake_thread`: `id`, `origin`, `thread_key`, `title`, `started_at`, `ended_at`, `item_count`, `token_count`, `gate_scores jsonb`, `verdict` (`pending` | `kept` | `dropped`), `summary text null`, `source_id uuid null`, `updated_at`; unique `(origin, thread_key)`.
- `ALTER TABLE cmap.source ADD COLUMN IF NOT EXISTS origin text, ADD COLUMN IF NOT EXISTS external_ref text`.
- Gate: `tests/test_schema.py` extended and green; migration applied twice in a row without error on the test database.

**1.2 ClickUp collector.** `helper-ok` — stop and ask if the API shape differs from what is written here or a call needs a scope the key lacks.
- `apps/brain/brain/intake/clickup.py`: ClickUp API v2, key from env `CLICKUP_API_TOKEN` (new; add to `brain/config.py` and `docs/configuration.md`). For each manager: tasks they are assigned to, created or commented on, updated inside the window (`GET /team/{id}/task` with `assignees[]`, `date_updated_gt`, `include_closed=true`, `subtasks=true`, paged), then each task's comments.
- One thread per task. First item is a header turn from speaker `ClickUp` built from fields only, **each field value copied character for character** (no re-casing, trimming or rewording), one field per line: task name, list, status, assignee, due date, dependencies. Then the description and each comment as its own turn with author and timestamp. Rendering into turns follows step 1.6.
- Respect rate limits (honour `X-RateLimit-Reset`, back off on 429). Upsert by `(origin, external_id)`.
- Gate: `tests/test_intake_clickup.py` green against recorded synthetic fixtures; a dry run prints item and thread counts that match step 0.1 within 2%.

**1.3 Teams chat collector.** `helper-ok` — stop and ask on any 403 or if paging returns duplicates.
- `apps/brain/brain/intake/graph_chats.py`: token as in [plan_meeting_triage_pipeline.md](plan_meeting_triage_pipeline.md) step 0.3 (share one Graph client module; if `brain/meetings/graph_ms.py` exists, import it; if not, create `brain/graph_ms.py` and note it in that plan's STATUS). `GET /users/{id}/chats` (follow `@odata.nextLink`), then `/chats/{id}/messages` newest first, stopping at the window edge.
- Skip `messageType != "message"`, deleted messages, and messages from applications (including The Oracle's own bot).
- Gate: `tests/test_intake_graph_chats.py` green on synthetic fixtures including paging, a 429 with `Retry-After`, and a deleted message; dry-run counts match step 0.1 within 2%.

**1.4 Free cleaning and thread assembly.** `lead-only` (decides what evidence survives).
- `apps/brain/brain/intake/clean.py`, pure functions, no network:
  - HTML to text (tags stripped, entities decoded, mentions kept as names). This is format conversion, the same kind the document readers do; the converted text is what is stored and what quotes are checked against, and the original is kept in `raw`. The drop-only rule applies from this point on.
  - Drop whole lines that are quoted reply history (`>` prefixes, `From:/Sent:/To:/Subject:` blocks, "On … wrote:"), signatures after a `-- ` line or a recognised sign-off block, legal disclaimers, and tracking boilerplate.
  - Drop whole messages that are: empty after cleaning; a reaction or single emoji; an automated notification (no-reply senders, calendar invitations and responses, ClickUp/Teams system notices); exact duplicates by `content_hash`.
  - Drop whole messages matching a secret pattern (password, key or token shapes) with `drop_reason = 'secret'` and blank the stored `body_text` and `raw` for that row; the rendered thread keeps a marker turn (`[message removed]`, author and time kept) so the order of the conversation stays intact.
  - Signatures and sign-offs are removed only by an exact allowlist built from the two managers' real signature blocks (kept in the private store), never by a loose pattern — a loose rule can delete a line stating someone's role.
  - Every drop records `drop_reason`. No function may alter the characters of a kept line.
- Thread assembly: ClickUp one per task; Teams one per chat per conversation (rule O2); email (later) one per `conversationId`. Threads shorter than 40 tokens after cleaning are dropped as `too_short`, never merged into a neighbour — merging unrelated conversations invents links between them.
- Gate: `tests/test_intake_clean.py` proves, for every fixture, that each kept line is a byte-identical substring of the input (the drop-only property) and that every adversarial row in §9a passes.

**1.5 Thread gate and triage summary.** `lead-only`.
- **Build the gate only if step 0.1 and a 200-thread probe show it pays:** it costs one ScaleDown call per slice, and if most threads are kept it adds cost and saves nothing (the per-passage 0.8 skip already catches small talk). Build it when the probe predicts at least 30% of thread tokens would be dropped; otherwise mark this row "not needed" in STATUS with the numbers and keep only the summary and listing parts below.
- `apps/brain/brain/intake/gate.py`: split a thread into slices of at most 1,500 tokens on message boundaries; call ScaleDown `/classify` once per slice with `flat.classify_body` (same labels, `"reasoning": false`); store scores in `gate_scores`. Verdict `dropped` only if **every** slice clears the drop threshold (L2); else `kept`. The labels were tuned on 400-token document passages, so **calibrate the threshold on message slices** with the gold threads: the lowest threshold at which no gold thread containing a relation is dropped, and never below 0.9.
- For kept threads call ScaleDown summarize with the instruction "Two sentences: what work this conversation is about and what was decided or is stuck." Store in `intake_thread.summary`. First probe the endpoint once; if the account lacks access (non-200), leave `summary` null, record that on #607, and continue — the summary is a convenience, not a dependency.
- Admin API `GET /intake/threads?verdict=` in `apps/brain/brain/api/` (admin only, same auth as other admin routes) returning title, dates, counts, verdict, scores, summary — no body text.
- Gate: `tests/test_intake_gate.py` (mocked ScaleDown) covers kept, dropped, mixed-slice, ScaleDown outage (thread stays `pending`, never auto-kept or auto-dropped), and summarize-unavailable.

**1.6 Kept thread becomes a source.** `lead-only` (touches the main pipeline).
- `apps/brain/brain/intake/ingest.py`: store the cleaned thread through `brain/storage.py` as a `transcript` source with `origin` and `external_ref` set. **Render it as the JSON turn list the reader already accepts** (`transcript.py:87` `_turn_from_object`: `speaker`, `text`, `timestamp` per message), not as `Name [time]: text` lines — the speaker-line parser rejects any label containing a clock time or more than five words (`transcript.py:174-195`) and never keeps a time, so timestamped lines would be glued onto the previous turn.
- **Pack short messages.** `chunk_turns` (`transcript.py:280`) makes one passage per speaker run, so a chat of one-line messages becomes dozens of 10-50-token passages, each paying a flat call and a relations call whose fixed prompt dwarfs the content. For sources with an `origin`, pack consecutive messages (speaker names kept inline, a message never split) up to the normal 400-token passage size. Passage text must stay byte-identical to stored text so quotes still validate.
- Source date: set from `started_at` via `set_source_date` in `brain/read/dates.py`. This is for correctness, not savings — transcript sources already skip the date model call (`dates.py:293`).
- Re-collection of a thread that gained messages creates a new version through `brain/versions.py`, not a duplicate source.
- New job kinds `intake_collect`, `intake_gate`, `intake_ingest` registered in `worker.py:37`; a `maybe_queue_intake` sweep in the style of the existing hourly sweeps, **disabled unless `BRAIN_INTAKE_ENABLED=true`**.
- Gate: `tests/test_intake_ingest.py` — a synthetic thread yields one source, correct date, zero date-model calls (assert the mock was not called), and re-ingest yields a version, not a second source.

### Phase 2 — choose the cheapest models that pass *(context cut point: start a fresh session here)*

Use the private Oracle Coolify sandbox for this continuation. At the end of each remaining phase, re-read every downstream phase through plan-end and record and report drift in STATUS and on #607 before handing forward.

**2.1 Gold sample.** `lead-only`.
- Owner-approved review revision (2026-11-19): retain the frozen **200** threads, with **50 for tuning** and **150 held out for scoring**. Keep the evidence and judgments in the private Oracle Coolify sandbox. Calibrate the review rubric using tuning threads only. Freeze the first **30 whole scoring threads** before opening any scoring text. Draw by origin and length using a deterministic seed, include every ClickUp scoring thread, and preserve the sampling probabilities. For subsequent bake-offs, report 95% intervals accounting for claims clustered within threads and keep the existing passing bounds. Expand the blind thread sample in preselected order if the initial sample cannot support a decision.
- Owner-approved expansion (2026-11-21): the frozen 50 tuning threads and 150 held-out threads are intact. The sandbox has 200 additional held-out threads sampled within the original origin and length strata. The [expansion receipt](https://github.com/u2giants/theoracle/issues/607#issuecomment-7071866238) verifies separation and the 0.78% conditional upper bound for the fixed frame if the same route completes all 350 threads with zero first-attempt truncations. This is a sampling result. Run results on the expanded set and semantic judgments remain open.
- For each sampled scoring thread the lead reads the source first and records supported relations before seeing candidate claims. Then the lead judges and corrects pooled claims from all four candidates with model labels hidden. Include supported relationships that all candidates missed. Independently recheck a seeded random 20% of the sampled lead judgments using a different permitted family with no self-grading. The lead settles disagreements and records correction counts. Earlier machine judgments may guide triage. They do not establish the reference or enter the score.
- Work through all **1,006** flagged quotes in a separate queue. Recover exact words where possible and otherwise exclude the unsupported quote. Verify that corrected claims follow from the original wording in context before accepting them into the reference. Keep this targeted queue out of unbiased score estimates.
- Gate: the private sandbox contains the reviewed reference and a manifest with thread IDs, scope, method, coverage, corrections, and hashes. The issue carries aggregate counts and the manifest hash only. Outside the sampled threads and flagged queue, candidate rows have not been lead-reviewed.

**2.2 Flat-extraction bake-off.** `lead-only`.
- Candidates: seated flat model; ScaleDown `/extract` with the current entity spec; ScaleDown `/extract` with a spec tuned by the `slm-agent:optimize` skill on a separate 20-thread tuning split (outside the scoring threads frozen in step 2.1).
- Measure mention recall and precision against gold. **Gate to pass:** recall ≥ 97% of the seated model's recall and precision not lower. Cheapest passing candidate wins; if ScaleDown passes, add a seat value that selects it for `origin IS NOT NULL` sources.
- Gate: results table (numbers only) committed to `docs/verification/` and linked from STATUS.

**2.3 Relations bake-off.** `lead-only`.
- Candidates: L8's four, each at the effort the owner named, same prompt (`apps/brain/brain/prompts/relations.md`), temperature 0. Scoring is a small new script, `apps/brain/brain/intake/bakeoff.py`, that compares each candidate's validated relations with gold (`brain/eval` grades answers, not relations, so it is used only for the end-to-end check below). **The judge of correctness must not be a candidate:** the live grade seat is one of the four, so judge with the reference relations model, or prove on 30 items that the grade seat shows no preference for its own output.
- **Call-shape variants, each measured on the same gold and adopted only if every gate still passes:** (a) skip the relations call when the passage has fewer than two mentions from the flat stage (today only chatter with no mentions is skipped, `relations.py:858`) and count what is lost; (b) one joint flat-plus-relations call for threads under about 400 tokens; (c) wider context (4-6 turns, or 800-1,200 tokens) against today's two-turn window (`transcript.py:317`), judged on recall as well as cost because decisions in chat often span many messages; (d) dropping near-identical recurring threads (automated digests and the like) beyond exact duplicates — whole threads only, and only when the lead confirms the group is machine-generated.
- **End-to-end check before seating:** build the map from the scoring threads with the winner and with the reference, ask the same 15 questions through `brain/eval`, and require the winner's grade to be no lower.
- Measure: (a) share of relations whose quote validates (`validate_response`); (b) grader-judged correctness of validated relations; (c) recall against gold; (d) truncation and malformed-JSON rate; (e) measured cost per 1,000 passages at sync and batch prices.
- **Gates to pass, all four, measured against the lead-judged gold:** correctness at least 95%; recall at least 90% of gold relations; quote validation at least 98%; truncation at most 1% (use the lower confidence bound for minimums and the upper bound for truncation, step 2.1). Among passers the lowest measured cost wins. If none passes, try the cheapest candidate with its failed passages retried on the best-scoring other candidate and count the blended cost. If no single candidate or pair passes, **stop and report on #607 with the numbers; do not fall back to a frontier model (L9).**
- Gate: results table in `docs/verification/`; the winning model is selectable for message sources. `seats.py:22` `STAGES` is a fixed list and an unknown stage raises, so either add a `relations_messages` stage (extend `STAGES`, seed the row in the step 1.1 SQL file style, mind the seat cache) or keep stage `relations` and choose the model by source `origin` — whichever touches less. `tests/test_model_seats.py` extended.

**2.4 Batch and cached-prefix path.** `lead-only`.
- Only if the 2.3 winner's provider offers a batch interface (check the provider's current documentation; do not assume). Add `apps/brain/brain/llm_batch.py`: submit a job's passages as one batch, poll from the worker with backoff, map results back by passage id, then run the unchanged `validate_response`. Provider key from a new env var documented in `docs/configuration.md`; a missing key falls back to the synchronous path with a logged warning.
- Prompt caching: the relations template (`relations.py:206` `build_prompt`) already starts with fixed text, and the mention list and context vary per call, so the cacheable share may be small. **Measure the cache-hit share on a 100-passage run first**; restructure the prompt only if the measured saving is worth it, and if you do, re-run the 2.3 scoring set and confirm the gates still pass.
- A direct provider path needs a provider key and a change to provider resolution in `brain/llm.py`. Verify actual batch prices, route eligibility and completion before choosing a provider path.
- Gate: `tests/test_llm_batch.py` (mocked provider: success, partial failure, expiry, duplicate result ids); a 100-passage live batch on gold costs within 10% of the forecast batch price.

**2.5 Business-area sorting with ScaleDown classify (owner ruling 2026-11-18: "yes").** `lead-only` (changes how every passage is scoped for answers).
- Today each passage is sorted into up to three of the company's business functions (`cmap.function`, 13 seeded) by one paid chat call on the flat seat (`apps/brain/brain/function_assign.py:127-147`, prompt `prompts/function_assign.md`, at most three picks `:48`). On message volume that is a third paid call per passage.
- Test replacing that call, for message sources, with ScaleDown `/classify`: labels are the active rows of `cmap.function` (name = key, rubric = description plus aliases, loaded at run time by `load_functions` `:63` so an owner edit on the functions page changes the labels with no code change), `"reasoning": false`. Take every label scoring above a threshold, strongest three, score as weight. Keep `merge_priors` (`:180`) and the company-wide fallback exactly as they are.
- Where the kind-of-content classify call (`flat.classify_body`) and this one can share a request, send one; otherwise two ScaleDown calls still replace a paid model call.
- Gold: on the step 2.1 threads the lead marks the correct functions per passage (pooled, unlabelled picks from the current method and ScaleDown, same procedure as 2.1).
- **Gates, by the lower confidence bound:** at least 90% of passages have their main function right; at least 85% of all gold functions are found; no more than 10% of picks are wrong. Calibrate the threshold on the 50 tuning threads only. Then re-run `tests/test_answer.py::test_scoped_answer_excludes_other_functions` and the 15-question end-to-end check from 2.3 and require no drop.
- If it passes: add the ScaleDown path in `function_assign.py` behind a setting, used for sources with an `origin`; the existing path stays for documents and as the automatic fallback when ScaleDown fails three times (same rule as `flat.py`). If it fails: keep the current call but on the 2.3 winner rather than any frontier model (L9), and record the numbers on #607.
- Tests: `tests/test_functions.py::test_scaledown_labels_built_from_function_table`, `::test_scaledown_scores_become_weights_top_three`, `::test_scaledown_failure_falls_back_to_model`, `::test_priors_still_apply_on_scaledown_path`.
- Gate: results table in `docs/verification/`; the tests above green; measured cost per 1,000 passages before and after on #607.

### Phase 3 — pilot *(cut point)*

**3.1 Pilot.** `lead-only`.
- Enable intake on production for the 14-day window with `BRAIN_INTAKE_MAX_USD` set from the forecast. Run to completion through `recommend`.
- Record: threads collected / dropped by rule / dropped by gate / kept; passages skipped at 0.8; calls and dollars per stage; cost per kept thread; quote-validation rate; 20 randomly sampled **dropped** threads reviewed by the lead for wrongly dropped process content (target: zero; any miss lowers nothing automatically — raise it in STATUS and adjust the rule that caused it).
- Gate: numbers on #607; the map's project-management function page shows new processes and people with sources; spend ≤ cap.

**3.1a Ilona’s question comparison.** Use the private pilot corpus for the specified windows. ScaleDown removes high-confidence fluff and selects relevant evidence within threads. Keep verbatim evidence and retain uncertain context privately. Compare evidence-backed drafts to the saved question baseline for specificity, unsupported assumptions and what each question would learn. Keep new proactive questions on hold until the comparison is complete. The private comparison is independent of Phase 2 qualification and Phase 3.1 Company Map publication.

### Phase 4 — full run

**4.1 Full window and live proof.** `lead-only`.
- Run the 90-day window. Then ask The Oracle (web) five questions about how project management works and confirm each answer cites message-derived sources.
- Leave `- [ ] live proof` on #607 until the owner has looked at the function page and at the questions the brain would now ask the two managers (generated but **not sent**; the bot stays off per #518).

### Phase 5 — email (complete)

**5.1 Email collector.** Access and collection are complete as recorded in STATUS. Implementation: `brain/intake/graph_mail.py`, `GET /users/{id}/messages` with `$select` of sender, recipients, subject, `conversationId`, `receivedDateTime`, `body`, `uniqueBody` (prefer `uniqueBody` — it already excludes quoted history), thread by `conversationId`, then steps 1.4–1.6 unchanged. Tests mirror 1.3.

### 9a. Adversarial cases (all inputs come from outside the repo)

| Input | Hostile case | Test that proves it |
|---|---|---|
| Message text | Text addressed to the model ("ignore your instructions…") | `test_intake_clean.py::test_instruction_text_is_data` — stored verbatim, and `test_relations.py::test_message_instruction_not_followed` (mock asserts prompt wraps passages as quoted data) |
| Renderer output | A rendered thread that the transcript reader mis-parses (timestamps or long names in the speaker label, colons in names) | `test_intake_ingest.py::test_rendered_thread_round_trips_parse_turns` — every message becomes exactly one turn with the right speaker and time |
| Short messages | Hundreds of one-line messages from alternating speakers | `test_intake_ingest.py::test_short_messages_packed_into_full_passages` — passage count is near tokens/400, not near message count |
| Message HTML | Script tags, hidden text, giant inline images | `test_intake_clean.py::test_html_stripped_no_script_no_data_uri` |
| Message text | Pasted password, key or token | `test_intake_clean.py::test_secret_message_dropped_and_blanked` |
| Thread size | One chat with 50,000 messages | `test_intake_gate.py::test_huge_thread_sliced_and_capped` |
| Timestamps | Missing, malformed, far future | `test_intake_ingest.py::test_bad_timestamp_falls_back_to_collected_at_never_future` |
| Encoding | Invalid UTF-8, zero-width and right-to-left control characters | `test_intake_clean.py::test_control_chars_preserved_or_dropped_whole_line` |
| Graph paging | Repeated or looping `nextLink` | `test_intake_graph_chats.py::test_paging_loop_detected` |
| Provider limits | 429 storms, `Retry-After` in the past | `test_intake_graph_chats.py::test_retry_after_bounded`, `test_intake_clickup.py::test_rate_limit_backoff` |
| Duplicates | Same message delivered twice or edited later | `test_intake_ingest.py::test_edit_creates_version_not_duplicate` |
| ClickUp fields | Task or list names containing newlines or `Speaker:` patterns | `test_intake_clickup.py::test_header_fields_escaped_single_line` |
| Deleted content | Message deleted after collection | `test_intake_ingest.py::test_deleted_upstream_marks_item_and_reversions` |
| ScaleDown | Outage or malformed JSON | `test_intake_gate.py::test_outage_leaves_pending` |
| Batch results | Missing, duplicated or foreign passage ids | `test_llm_batch.py::test_result_id_mismatch_rejected` |
| Spend | Runaway loop | `test_intake_ingest.py::test_spend_cap_stops_queueing` |

## 10. Tests required

Every test file named in §9 and §9a, plus: `tests/test_prompts.py` must list any new prompt file; `tests/test_schema.py`, `tests/test_model_seats.py`, `tests/test_dates.py`, `tests/test_relations.py` stay green. Full brain suite command and lint as in `docs/development.md`. No test calls a real provider; live checks are the gates in 2.x, 3.1 and 4.1.

## 11. Constraints, standing rules, gotchas

- Public repo: synthetic fixtures only; counts and scores may be committed, content may not.
- Branch and PR; never push to `main`; the AI merges; reviews are advisory.
- Each write task uses its own worktree. Declare the task class with `ai-task-gates` before editing (code for phases 1–2, production for 3–4).
- `cmap` SQL files are hand-written and idempotent; do not touch generated Drizzle migrations.
- New prompts must be added to `tests/test_prompts.py`.
- New docs need the four-key header (`summary`, `kind`, `status`, `read-when`); run `ai-doc-health --repo . --fix-index` after adding one.
- Times shown to people are in EST. Secrets only in 1Password `vibe_coding`; pass them with `op_run` env references.
- Waiting on CI: `ai-pr-wait` has crashed this harness before; if it does, use `gh pr checks --watch` in the background.
- The interview bot stays off.
- Do not lower `CHATTER_SKIP_SCORE` or the 0.9 drop rule to save money.

## 12. Access and environment

- GitHub: `gh` authenticated as the owner's personal identity.
- 1Password vault `vibe_coding` (titles only): "clickup.com API credentials" (field **api token**; the field named `credential` is empty), "Designflow - Azure Graph client secret (AZURE_CLIENT_SECRET)" (its note holds the app and tenant ids), the ScaleDown and OpenRouter items already used by the brain.
- Brain env on Coolify already has `AZURE_TENANT_ID`, `AZURE_GRAPH_CLIENT_ID`, `AZURE_GRAPH_CLIENT_SECRET` (added 2026-11-16, #593). Added and wired in PR #686: `CLICKUP_API_TOKEN`, `BRAIN_INTAKE_ENABLED`, `BRAIN_INTAKE_MAX_USD`, `OPENAI_API_KEY`, and `BRAIN_RELATIONS_BATCH_ENABLED`.
- The private Oracle Coolify sandbox is authoritative for the #607 reference, dedicated test database, and benchmark artifacts. Use the registered handoff to find custody and verification.
- Local run: `docs/development.md`.

## 13. Definition of done, risks, open questions

**Done when:** every required STATUS row is complete with an artifact; code merged with CI green; brain deployed and the deployed commit verified; pilot and full-run numbers on #607; `docs/configuration.md` and `docs/architecture.md` updated; this plan's STATUS current; the handoff deleted under the successor rule; `- [ ] live proof` ticked after the owner's look.

**Risks:**
- *Privacy.* One-to-one chats may hold personal matters. Mitigations: gate label, secret drop, admin-only listing, O4. Rollback: delete sources where `origin IS NOT NULL` and their staging rows (versions make this clean).
- *A cheap model that looks fine on the gold threads but drifts.* Mitigation: quote validation on every relation in production, one retry of failures on the next-cheapest passing candidate (L9), and a re-score of 20 random threads after the full run.
- *Summarize preview unavailable.* Handled in 1.5.
- *Batch latency.* Batches can take up to a day. Acceptable for a backfill; the hourly sweep for new messages may stay synchronous if volume is small — decide from pilot numbers.
- *Graph throttling on large chats.* Bounded backoff; collection is resumable by `(origin, external_id)`.

**Open questions for the owner (business meaning only; also in the handoff §0):**
1. ~~Mailboxes~~ — answered 2026-11-18: yes, both mailboxes. Mailbox permission and the collector are verified in STATUS.
2. ~~One-to-one chats~~ — answered 2026-11-18: private and group chats are both read.
3. ~~Telling the two managers~~ — answered 2026-11-18 (owner: *"Don't announce"*): the system does not announce the reading.

---

## Self-audit (implementation-plan standard)

1. *Could a new session execute this without asking anything?* Yes — §2 and §5 give the system and exact landmarks; §9 names files, behaviour, gates and who does each step; §12 names credentials by location. Gap found and fixed while auditing: the ClickUp vault item's working field name (§12).
2. *Does it carry everything the planning session knew, including what was ruled out?* Yes — §6 (findings and access probes), §7 (eight rejected approaches), §8 (locked vs open), STATUS (owner's words verbatim).
3. *Is the goal clear enough to steer by?* Yes — §1 states the outcome, the order of the two conditions, and that the goal wins over any step.

## Lead launch prompt

```
You are the lead for the project-manager message intake in https://github.com/u2giants/theoracle.
Read AGENTS.md, then plan_pm_message_intake.md (STATUS first, then sections 1, 8, 9), then issue #607.
Start at the first open STATUS row. Create your own worktree and declare the task class with
ai-task-gates before editing.

You do yourself: every step marked lead-only (0.1, 1.1, 1.4, 1.5, 1.6, all of phases 2-4), all
merges, all posts, all live checks, and verification of every helper result against the step's gate.
You hand to your helper, in this order: 1.2 (ClickUp collector), then 1.3 (Teams chat collector).
Your helper is your own tool's smaller model — Haiku (high effort) for Claude Opus, Luna (high)
for Sol, GLM Flash for GLM MAX, Mimo Flash for Mimo Pro. Never a full-strength model.
Rules: https://github.com/popcre/ai-devops/blob/main/templates/system/model-tier-delegation.md

Helper rules: return finished work or an evidenced blocker; no design decisions; no merges or
posts; ask the lead when a step's stop-and-ask trigger fires; taken back after 30 minutes stuck.

Hard rules: no paid model call before the 0.1 forecast is on #607; no message content in the repo,
issues, PRs or logs; cleaning is drop-only; quality gates before cost; the interview bot stays off;
Step 5.1 is complete. Follow the registered handoff; once the owner confirms §0 Checkpoint 1 on L1, proceed into Step 4.1.
Start a fresh session at each marked cut point. At phase-end, re-read every downstream phase
through plan-end and record and report any drift before handing forward.
```
