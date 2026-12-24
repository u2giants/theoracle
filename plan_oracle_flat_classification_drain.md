---
summary: "Bound Oracle passage classification so large documents can resume after a safe Brain release."
kind: plan
status: open
read-when: a large classify_extract job blocks a Brain release or Oracle passage-classification work needs resumable scheduling
---

# Oracle resumable passage classification

## 1. Goal and STATUS

Oracle should keep processing a large document over time while making room to install updates safely. An employee should receive the same evidence and answers after an update as if the document had run without an interruption. If a step conflicts with this goal, the goal wins — stop and flag it.

Start at steps 3 and 4 from current upstream. [Planning handoff](https://github.com/u2giants/theoracle/blob/3dd8286ef87d7afc3c74b9d6927dee8c4a9ec99b/HANDOFF.d/2026-12-10T2209Z-edge-dev4-codex-flat-classification-drain.md). Track delivery and release on [#768](https://github.com/u2giants/theoracle/issues/768).

| Step | Status, 2026-12-10 | Verification |
|---|---|---|
| 1. Bound the work and document the state contract | Done | The isolated old-handler reproduction and debate evidence are recorded below. |
| 2. Implement resumable classification | Done | Implementation on [#1288](https://github.com/u2giants/theoracle/pull/1288). The four flat checkpoint regressions in `apps/brain/tests/test_flat.py` passed. |
| 3. Exercise the drain and measure quality/capacity | Partial | 1,553 tests and Ruff passed on the isolated stores. The drain fixture below confirmed bounded admission. A read-only production sample observed two stored checkpoints and one same-job advance with its attempt count unchanged. Measured live on December 11: during one drain [two attachment classifiers stopped at checkpoints](https://github.com/u2giants/theoracle/issues/768#issuecomment-7621791398) and active work fell from four jobs to one. Provider delay and final table-mapping time are still unmeasured. |
| 4. Release and prove it | Partial | [The 7:04 PM EST release](https://github.com/u2giants/theoracle/issues/768#issuecomment-7604839756) served image `57406938`, which contains #1288. Releases on December 11 [reached zero active jobs before deploying](https://github.com/u2giants/theoracle/issues/768#issuecomment-7621370172). Repeatable non-admin answers still need proof; that is the Phase 5 regrade in `plan_context_layer_and_messy_stream_brain.md`. |

## 2. Application

Oracle is POP Creations' internal knowledge service. The Next.js web app at https://oracle.designflow.app talks to the FastAPI Brain at https://oracle-brain.designflow.app. The Brain runs on Coolify. Supabase stores the private Company Map in schema `cmap`, while FalkorDB serves graph queries. Repository `u2giants/theoracle` uses short-lived branches into `main`. A main build publishes an immutable Brain image. See [deployment](docs/deployment.md).

## 3. Trigger and reproduction

[#1256](https://github.com/u2giants/theoracle/pull/1256) merged the ClickUp timing answer at `ad625eea`. [Its image build](https://github.com/u2giants/theoracle/actions/runs/48618823984) passed. Releases could not drain active work. The [second attempt](https://github.com/u2giants/theoracle/issues/768#issuecomment-7597803177) fell from 22 to 8 jobs. The 6,909-passage run had output for 16 passages. [The later attempt](https://github.com/u2giants/theoracle/issues/768#issuecomment-7598439026) independently verified live progress and again restored normal processing. At 3:59 PM EST, two classification jobs were running, nothing was queued for that stage, and one had run for 112 minutes. The 9,217- and 6,909-passage runs had results for 819 and 134 passages respectively, with 160 and 20 written in the preceding 15 minutes. Reproduce without paid calls by seeding more than one worker wave in the isolated Brain tests, holding a fake provider call open, requesting drain and observing the existing job remain running until every source passage finishes.

## 4. Scope

Deliver bounded, resumable flat classification in the existing worker and prove a complete replay plus safe drain. Track storage of passage outputs, usage, classified chatter, retry/failure, downstream mapping and relations. Release through #768, then prove the original ClickUp answer as an ordinary employee. Outside scope are model/provider/prompt changes, replacing the queue, widening provider concurrency, retroactively interrupting already-running production jobs, direct production SQL writes, unrelated decisions backlog, and generalized slicing of unrelated whole-map jobs.

## 5. Current state

Baseline `ad5bb9cc`. In `apps/brain/brain/extract/flat.py:508–541` the handler loads ordered source passages and existing flat outputs keyed by prompt hash. `handle_classify_extract` at line 662 fans the entire remaining source into eight threads. Each completed passage is stored and embedded immediately by the handler. Lines 725–748 map deterministic metadata/tables, record usage, raise cap errors, and enqueue relations. `_record_usage` at line 620 currently writes one job's accounting. `worker.py:240–272` claims a job under a row lock and increments attempts. `finish_job` and `record_result` at lines 304–366 mark success or retry/failure. `run_worker` at line 521 uses the durable drain to stop new claims. `requeue_orphans` recovers only jobs from a dead prior process. `chain.py:111–185` reconciles extracting sources that have no active flat or relations job. `read/pipeline.py:122` replaces chunks on reread. #1280 (`889ddc1e`) moved scheduling off the main worker thread, without slicing flat work.

## 6. Evidence and cause

The running image at 3:59 PM EST was `b20b6ec3` and had 16 document workers, the supported ceiling in `config.py:125`, and eight relations workers. The problem is ownership of a whole large source by one job. Spreading additional documents across workers cannot free a job already processing one giant source. Provider observations in a 10-minute log window were eight OpenAI and one OpenRouter rate limits across all workloads, with zero connection-pool timeout messages. A host snapshot showed eight CPUs, 5.26% container CPU and 8.3 of 30.6 GiB in use. These observations do not measure capacity over time or assign rate limits to a source. The 13-connection default preserves access for API reads within a 15-client upstream pool. A separate decisions queue and whole-map summaries can also affect the release window. Confirm fresh production state before every live action.

A second read-only snapshot at 5:12 PM EST found 1,703 and 233 passages with stored output in the two active jobs. The recent 15-minute counts were 185 and 19 respectively. These were active jobs with continuing writes. Safe deployment of the first fix still depends on their completion or another authorized product release path. Repeatedly starting a drain while this evidence is unchanged only delays unrelated work.

## 7. Rejected approaches

- Raising document workers above 16 asks other sources to run simultaneously and does not shorten the current unit of work. Raising within-source concurrency risks rate limits and answer contention without a throughput test.
- Changing providers, model routing, prompts or pricing changes quality and cost. Separate comparison on real evidence would be required.
- A forced rollout or manually resetting production jobs breaks the release contract while demonstrably active tasks are writing. The orphan sweep repairs unexpected stops after the fact. It is not a planned drain.
- Checking for drain after the last passage or marking a partial source done would preserve the very blocker or expose incomplete processing downstream.
- A cursor by ordinal alone can skip replacement content on reread. Reuse durable output and include generation protection if storing a cursor.
- A fixed large batch of submitted futures without a drain check still leaves a worker occupied after a release is requested.

## 8. Design decisions

Locked for this plan, December 10, 2026. Keep the normal product path, source/citation quality, existing pricing, current worker/provider fanout ceilings, failure visibility and approved release rules. A checkpoint is successful progress, so it must not consume failure retries or notify an employee of failure. Preserve a queued/running marker across the boundary and publish no identifiers or real evidence in GitHub receipts. A live in-flight HTTP call may finish. Let it complete. Separate release responsiveness from raw throughput.

Chosen design. Requeue the same job row in one transaction and preserve its original age, accumulated usage and real attempt count. Fence final writes with the claim timestamp and rechecked source generation. Use keyset paging over 64 passages plus lookahead, at most eight admitted per wave, and a two-minute admission budget checked between waves. Delay a main-lane continuation by three seconds only when other document work is ready. The provider and finalizer tail can outlast an admission budget. Measure it separately and fail the live release proof if it prevents the drain. If it does, use a cooperative stop before additional provider requests, including retries, with a typed deferral that leaves the passage pending. Do not change releases to kill active requests.

The continuation cursor holds the first chunk ID of the generation, last consumed ordinal, and prompt hashes. The old generation cannot advance a replacement source. Changed prompt hashes reset traversal so old outputs cannot skip new processing. A successfully completed wave records outcomes or terminal chunk failures before the cursor advances. A true retry resets traversal and the attempt's frontier cap, and reuses existing compatible results. This preserves observed retry behavior, while normal yields preserve the cap and all usage.

## 9. Ordered work

1. **Define the state contract — lead-only, production outcome.** Re-read `flat.py` around `_load_done_state`, `_write_outcome`, `_record_usage` and `handle_classify_extract` and map all result cases including classified chatter, permanent chunk failure, deferred provider caps and a re-read that replaces IDs. Review `worker.py:finish_job`, `chain.py:_heal_sources`, `read/pipeline.py`, and `api/sources.py` retry/re-read callers. Document the exact scope of checkpoints and what downstream sees. Gate: the existing flat tests pass and the old drain-starvation test fails on unchanged code. Do before step 2.
2. **Implement resumable waves — lead-only, durable transitions.** Update `flat.py:handle_classify_extract` and the existing claim/finish path in `worker.py` or the producer's transactional job helper. Keep at most one active chain per source per run. Admit a small bounded set of chunks at a time, give other ready sources a turn, and leave pending chunks eligible. Return an explicit successful continuation result, distinct from a failure with retries. Make the result transition atomic so healing does not see a gap and readers cannot claim two continuations for one active predecessor. Preserve usage per chunk and existing downstream readiness. If using persisted options, ensure stale generations resume safely from current chunks. Only terminal finalization maps and schedules relations. Gate: tests in §10 pass with realistic retries and recovery. Do before step 3.
3. **Prove scheduling and verify results — lead-only, service invariants.** Extend `apps/brain/tests/test_flat.py` and the existing worker or chain integration tests. Force a drain during a wave and let in-flight calls complete. Verify zero running flat claims, a durable queued successor or yielded job, resumed work, and exactly one downstream transition. Test two sources with one reader lane to check fairness. Compare sorted semantic outputs, used calls, and final status across contiguous versus resumed runs. Measure no growth in queue latency for short synthetic documents and no extra model calls for completed passages. Run Ruff and full isolated Brain suite. Checkpoint before release and reread §13.
4. **Release and accept — lead-only, production.** Verify exact CI/image, then take #768 release slot. Existing running pre-fix workers cannot yield retroactively. Wait for zero active jobs within one ≤30-minute window, or restore workers, mark blocked and release the slot. After deployment confirm the version, health and resume. Observe a new large document safely yield on a controlled drain and resume, and verify counts only, passage survival and one downstream completion. Verify #1256 /answer as a non-admin with citations, count, median and coverage against the read-only query. Post a signed counts-only receipt on #768. Gate: all definition-of-done checks below. Do not leave a paused worker behind.

| Boundary | Adversarial case | Named test |
|---|---|---|
| Provider calls | Slow in-flight call with drain arriving between two scheduling waves | `test_flat_drain_finishes_admitted_wave_and_queues_remainder` |
| Provider decisions | Already-classified chatter and terminal failure do not cause endless yields while cap-deferred passages remain eligible | `test_flat_yield_preserves_terminal_and_deferred_passages` |
| Worker/queue | Repeated old-claim result cannot requeue a new claim or duplicate final relations | `test_flat_drain_finishes_admitted_wave_and_queues_remainder` |
| Source replacement | Re-read replaces chunk IDs during a pause | `test_flat_claim_limit_yields_to_ready_source` |
| Document size | A large source and a new short source share a lane | `test_flat_claim_limit_yields_to_ready_source` |
| Usage/evidence | Stored output and usage survive a yield and true retry, with no second paid call to a finished passage | `test_flat_frontier_cap_survives_a_yield_until_the_real_retry` |

## 10. Tests

Use the behaviors named above, plus existing `test_chatter_chunks_skip_extraction`, `test_one_bad_chunk_does_not_lose_the_source`, `test_prompt_change_replaces_not_duplicates`, and existing worker, chain, intake and relations regressions. Keep existing flat-only CLI/test callers working. Run `uv sync --locked`, `uv run ruff check .`, then `uv run pytest` from `apps/brain` with explicit isolated connection variables. Full Brain and CI must pass. Synthetic data only in GitHub.

## 11. Standing constraints

Read `AGENTS.md`, relevant index entries and deployment policy from current main. Declare code and check each stronger action. Use a dedicated upstream worktree, targeted staging, a PR into main and an immutable image via the normal release. No manual production SQL. No change to existing source retention, visibility, content, model seats, quality threshold, or long provider-owned OpenAI relations batches. Document any remaining release blocker on the same #768 issue. Sign posts and use EST/EDT for human times. Do not make a new holds mechanism beyond 30 minutes. Reviews give advice. No GUI work is involved.

## 12. Access and local environment

The Windows checkout is under `D:/repos/oracle`. Use GitHub account `u2giants`. For tests use separate pgvector Postgres and FalkorDB services with explicit `DATABASE_URL` and `FALKORDB_URL`. The earlier task used dedicated Docker ports 55473/56473. Choose an unused local database/graph pair for this implementation. Never use `brain_test` on 55432. The Brain service exposes authenticated `/worker/drain` and `/answer`. See `docs/deployment.md` and `brain/api/deps.py`. Vault `vibe_coding` items are the Oracle release-scoped Coolify API token, Oracle Brain shared token, and Oracle read-only verification through its session-pooler field. Use protected injection and verify transaction read-only before database measurements. The live non-admin check uses the existing authorized Brain employee path and must show admin routes are denied. No credentials in briefs, repo or output.

## 13. Definition of done, recovery and remaining uncertainty

- [ ] A safe checkpoint stops admission of new passage work while existing results survive, retries stay bounded and no sources disappear. Downstream runs only after flat is terminal.
- [ ] Fresh-store tests pass, CI passes, merged SHA and immutable image match the healthy Brain, then normal processing resumes. Record elapsed time and state before/after.
- [ ] Live large-source proof verifies release safety and the original employee answer with correct counts, median, uncertainty and usable citations. Update the STATUS and check off the same #768 proof.
- [ ] Record any remaining longest job class and its progress. A release blocked by a whole-map or provider-owned stage remains visibly blocked despite passing the flat-specific implementation check.

Performance risks include repeated input rescans and starvation by a repeatedly yielded old row. Reliability risks include a duplicate handoff, stale chunk identity, untallied usage and a late stage marked done too early. Prove these before release. For rollback with queued checkpoints, use an image containing #1288 through the normal drain. In isolation, the pre-#1288 handler could resume stored passages and queue relations but overwrote accumulated usage on the parked job. Preserve stored per-passage outputs and their accounting. No actual throughput improvement is claimed without a measured run.

An isolated 9,217-passage rehearsal on December 10 opened drain during the first
wave of eight simulated slow calls. The existing calls finished, zero claims
remained running after 0.18 seconds, and the same job returned to the queue.
This measures the worker checkpoint. Real provider delays and terminal table
mapping still need live evidence. The separate [ClickUp answer receipt](https://github.com/u2giants/theoracle/issues/768#issuecomment-7602727632)
shows one successful employee answer and variation on subsequent checks.

A follow-up rehearsal exercised 9,217 passages against isolated PostgreSQL and
FalkorDB. Eight admitted tasks each received one simulated 429 and then
succeeded. All eight stored outputs survived and the running count reached zero
in 0.373 seconds. With remaining passages preseeded, the real table mapper
processed 9,217 rows and links in 37.998 seconds. The claim finished in
38.693 seconds and produced one relations job despite submitting the terminal
result twice. The prompt-change regression in
`apps/brain/tests/test_flat.py` independently covers all three prompt hashes.
On the running release, a read-only comparison found two checkpoints. The
same active job moved from ordinal 88 to 97 with its attempt count unchanged.

### Debate record

- **GLM-5.4, independent:** same-row transition with a claim fence. Use durable terminal state rather than a cursor unless scans justify paging. Identified the combined provider retry tail and recommended stopping additional sends mid-wave if needed. Retain a fresh cap on a real retry and measure rather than promise drain time.
- **GLM-5.4, after hearing Muse and Codex:** agreed to guarded ordinal paging, same-row checkpoint, atomic final handoff and bounded admission. Withdrew the suggested one-time forced release after accounting for lost work and unrecorded model usage. Required traversing completed-only pages without parking and measuring a slow provider and terminal mapping tail before deployment. Both reviewers agreed on the queue design. Their remaining difference is whether a true retry may start a fresh frontier cap.
- **Muse Spark 1.3, independent:** preferred fresh successor and ordered paging for per-slice accounting. Also identified the two-transaction enqueue crash, claim ordering, generation change, and terminal handoff risks. In its second round, Muse accepted the same-row approach when transactionality, accounting and the generation fence were explicit. Muse favored retaining a hit cap until raised. Codex retains the already implemented true-retry behavior and verifies that an ordinary yield never refreshes the cap.
- **Codex decision:** same-row transaction with a guarded cursor to bound each database read to the pages it will process. The first chunk ID changes on reread, prompt changes reset the cursor, and error retry resets attempt-local progress. Keep the fully written output as the durable evidence. Preserve provider routing. Treat preemption of provider retries and unsliced finalizers as measurable follow-ups, not evidence that the new release will meet a hard deadline.

### Self-audit

1. A fresh lead can execute this from §§2, 5, 9–13 with concrete entry points, store isolation, tests and release evidence. The open state-contract choice in §8 identifies the evidence needed to settle it.
2. §§3, 5–8 capture the production receipts, current behavior, caveats and rejected alternatives. Hold limits and the old-runtime bootstrap blocker are explicit in §§9 and 11.
3. §1 defines the business outcome. §§8 and 13 make evidence completeness and a safe resume the deciding tests if a proposed implementation diverges. All thirteen sections are present and this plan and its handoff cross-link.

```text
Work in u2giants/theoracle on #768. Read AGENTS.md, this plan's STATUS, §§8–13 and the linked handoff, then re-read downstream phases at each cut. Own steps 1–4. They are all lead-only because they decide durable work state, verification, or production rollout. If a future step is safely marked helper-ok, your helper is your own tool's smaller model — Haiku (high effort) for Claude Opus, Luna (high) for Sol, GLM Flash for GLM MAX, Mimo Flash for Mimo Pro. Never a full-strength model. Follow https://github.com/popcre/ai-devops/blob/main/templates/system/model-tier-delegation.md. A helper returns verified finished work or the exact evidenced blocker, does not make design, merge or posting decisions, and hands back blocked work after 30 minutes. Run the actual isolated gates yourself. Keep #768 open until healthy exact-image and ordinary-employee live proof.
```
