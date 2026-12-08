---
summary: "Four evidence-led changes to Oracle answer retrieval, source replacement, embedding writes and trigger lookup paths."
kind: plan
status: done
read-when: implementing or verifying the Oracle database advisor follow-up
---

# Oracle database improvements

Employees should get timely, source-backed answers while Oracle updates its knowledge reliably. [Parent #1072](https://github.com/u2giants/theoracle/issues/1072) owns the outcome.

## STATUS

All four phases merged to `main` and have live proof recorded in their issues.

| Phase | Status | Child and recorded evidence |
|---|---|---|
| 1. Employee search | ✅ done | [#1073](https://github.com/u2giants/theoracle/issues/1073) — PR #1085 (`e16f06c3`, live on `3120933c`); live `pg_stat_statements` + `/answer` proof recorded |
| 2. Source replacement | ✅ done | [#1074](https://github.com/u2giants/theoracle/issues/1074) — PR #1086 (`ca27bd3b`, live on `78a1fe0a`); 145k rehearsal + live `process_event_chunk_idx` validity & `EXPLAIN` proof recorded |
| 3. Embedding persistence | ✅ done | [#1075](https://github.com/u2giants/theoracle/issues/1075) — PR #1087 (`514aacce`, live on `78a1fe0a`); 10k-HNSW benchmark + live `unnest` batch proof & searchable 1024-dim chunks recorded |
| 4. Trigger hardening | ✅ done | [#1076](https://github.com/u2giants/theoracle/issues/1076) — PR #1088 (`2c2a9e2e`, `pnpm --filter @oracle/db migrate` + live on `78a1fe0a`); 8/8 `pg_proc.proconfig` pinned & triggers verified live |

## 1. Ultimate goal

Reduce waiting for answers and document processing while protecting which sources employees see, preserving the exact quotes behind answers and keeping database checks effective. If a step conflicts with this goal, the goal wins — stop and flag it.

## 2. Application

Oracle is the employee-facing Company Map. The Vercel web app calls the Python brain on Coolify. The brain reads and updates passages (“chunks”), entities and evidence in Oracle's dedicated Supabase Postgres database. The mainline and release paths for [u2giants/theoracle](https://github.com/u2giants/theoracle) are in [deployment](docs/agents/13-deployment.md). Service identifiers are in the [inventory](docs/agents/09-container-and-service-inventory.md).

## 3. Trigger and reproduction

A December 8 production advisor review found an entity-search statement taking about 119 seconds once. A scoped candidate-first statement also took about 43 seconds once. Neither observation establishes typical employee latency. The source-delete statement averaged 641 ms over 285 calls; 9,029 individual embedding updates accumulated 669 seconds. These are historical statement times. Reproduce using approved private samples in a representative rehearsal, scope sizes, current image revision, normalized statement shape, reset window, call count and end-to-end elapsed time. Collect plans with actual rows and buffers in rehearsal; use passive measurements and nonexecuting plans on live. Keep private inputs and raw plans with literals outside public issues.

## 4. Scope

Four children own the four outcomes. Excluded: widening access or adding row policies, merging employee policies, broad foreign-key indexing, dropping “unused” indexes, moving extensions, changing sign-in capacity, deleting backup tables, redesigning approver keys, changing models or retraining embeddings. The two direct client roles had no access to all 69 flagged tables. Revisit deferred recommendations only with a separate workload or business need.

## 5. Current state

Source baseline on main: `dbe19511556b`. This plan introduces documentation only; confirm the deployed image independently. [Answer selection](apps/brain/brain/answer/answer.py) at lines 895–984 already selects a bounded nearest pool before checking live evidence. [Source replacement](apps/brain/brain/read/pipeline.py) at lines 83–102 locks affected entities, deletes old chunks and rebuilds them. [Embedding persistence](apps/brain/brain/embed.py) at lines 244–262 already commits once. [Structured mappings](apps/brain/brain/sql/047_structured_mappings.sql) define process events. [Brain trigger](apps/brain/brain/sql/028_source_versions.sql) line 30 and [department trigger](packages/db/migrations/sql/61_departments.sql) line 101 establish two owners. Six other definitions were absent from this checkout; phase 4 requires provenance before editing.

## 6. Findings

The historic slow search and current SQL differ. Search also includes lexical and alias matching; isolate each arm. Entity vector index usage was zero in the observed window, which does not establish redundancy. Source-side chunk ordering already has a used index. A live nonexecuting plan scanned roughly 145,000 process events by chunk; the object-link lookup could use an existing index. These are candidate costs, not measured causal shares. Embedding provider batching already exists; the residual overhead is per-row SQL submission and vector-index maintenance. The eight flagged functions executed with caller privileges; the live check found no direct anonymous execution path. This makes hardening routine.

## 7. Rejected approaches

Do not reintroduce a join across all mentions ahead of ranking; the existing code documents its timeout. Do not widen the candidate pool or weaken source filters to conceal missing results. Do not add both child indexes by default or change delete cascades. A new transaction per embedding batch would change all-or-nothing behavior. Do not replay destructive statements in production for timings. Moving extensions or granting rights would introduce separate compatibility or access changes.

## 8. Decisions

Locked on December 8: priority follows the table above; maintain access, provider, vector dimensions, retries, meaning of history, eligible sources and evidence. Keep the existing vector index throughout. Open engineering choices include query shape, whether the process-event index earns its cost, batch size and the minimal trusted namespaces each trigger needs. When a current fix already meets its gate or a candidate fails to outperform baseline, document the measured result and retain existing behavior.

## 9. Execution

Each phase has a lead-only implementation and live acceptance step. Search logic controls employee-visible evidence; cleanup and hardening change schema; batching changes persistence and rollback. A helper may execute the named deterministic test cases in §10 only (helper-ok). Return command, revision and pass/fail output; stop and ask the lead if the fixture, assertion or expected result needs reinterpretation. Baseline collection in rehearsal can overlap, but serialize schema releases and compare one performance change at a time. A closed child holds nothing. No review or idle hold above 30 minutes.

1. **Search.** Start at `_select_entities` and compare the serving revision with the baseline. Benchmark the same scoped/unscoped questions with present, historical, retracted-only, sparse, lexical-only and alias evidence. Separate DB time, spills, source filters and total answer time. Run paired warm trials and record cold behavior separately. For current slow arms compare plans, change only the dominant join/filter, and rerun accepted answer fixtures. Record median and tail, sample size, evidence IDs, citation coverage and failures. Pass when repeated trials improve elapsed time beyond baseline variability with no loss of accepted evidence or eligibility, then verify a representative employee question live. If already resolved, identify the fixing revision and attach matching live timing.
2. **Cleanup.** Follow `_store_chunks` through child deletes. In a production-scale rehearsal, compare replacement of identical small/large fixtures before and after adding a single leading btree on `cmap.process_event(chunk_id)`. Inspect existing valid indexes including partial predicates first. Use a new idempotent brain migration with next available number under `apps/brain/brain/sql/`. Measure total transaction time, affected rows, build time, lock duration and additional insertion cost. Rehearse startup twice. If startup locking is excessive, defer the build for the owner's supported online migration route; avoid running concurrent index creation inside a transaction. Pass when matching rows disappear, unrelated sources survive, cleanup improves reproducibly and normal ingestion remains healthy. Verify index validity, plan and comparable ordinary replacements live.
3. **Embedding writes.** Inside `embed_and_store`, benchmark the current loop against bounded parameterized set-based updates keyed by chunk ID in one transaction. Validate pairing before sending, preserve existing handling of missing rows and deterministic last-write behavior for repeated IDs. Exercise empty input, multiple batches and mid-batch failure. Keep provider requests, ordering, validation and logging behavior. Measure the persistence stage and whole ingestion separately with identical prerecorded vectors and multiple source sizes. Choose the smallest reliable change with a repeatable total-time gain and no regression in retry/correctness; otherwise publish a no-change result. Verify fresh ingestion yields searchable, correctly paired passages.
4. **Function lookup paths.** Inventory exact signatures, current definitions, trigger bindings, owners, grants, execution mode and referenced objects using read-only catalogs. Cover relation_status_guard, departments_touch_updated_at, enforce_business_detail_shape, enforce_business_element_object_shape, enforce_business_object_kind_identity, enforce_business_path_process_only, enforce_business_relation_object_shape and prevent_model_coverage_conversion_event_mutation. Locate the canonical definition for each by exact name and ownership history. Where provenance is missing, record that subset on #1076 and continue confirmed owners. Add forward migrations in the owning repo; retain signatures, owners, rights and timing. Qualify application objects and set a fixed trusted search path with temporary namespace last if needed. Exercise each binding on a disposable database, including error paths and same-name objects in an untrusted namespace. Pass when definitions resolve the intended objects under varied caller paths, all eight warnings are reconciled, triggers retain behavior, and ordinary operations succeed live.

## 10. Tests

Use real Postgres fixtures in [brain tests](apps/brain/tests). Preserve existing retrieval, re-embedding, process events and schema tests. Add the named regressions below only if equivalent coverage is absent. Public trigger tests belong with their owning migrations and must exercise each affected binding.

| Input and adverse case | Regression name | Expected result |
|---|---|---|
| Employee question with empty or restricted scope and high-scoring out-of-scope evidence | test_entity_search_preserves_scope_and_floor | No scope escape or below-floor vector match |
| Historical or retracted sources, lexical-only and alias-only matches | test_entity_search_retains_eligible_evidence | Live citations preserved; superseded only in history, retracted never |
| Replayed source with shared and exclusive evidence | test_replace_chunks_preserves_other_sources | Correct cascades and stable unrelated evidence on replay |
| Empty, repeated and out-of-order chunk IDs across batches | test_embedding_batch_preserves_pairing | Existing final vectors and no work on empty input |
| Wrong dimensions, count mismatch or failure after the first batch | test_embedding_failure_rolls_back_all_batches | No partial commit; valid retry matches baseline |
| Caller search path with shadow objects; valid and invalid rows for each trigger | test_trigger_lookup_path_preserves_contract | Same accepted and rejected operations and intended timestamp/mutation behavior |

Run `uv sync`, `uv run ruff check .` and `uv run pytest` in `apps/brain` against disposable services from [Brain CI](.github/workflows/brain-ci.yml). For triggers outside this suite also run the migration owner's declared database tests. Keep benchmarks distinct from pass/fail timings on shared CI.

## 11. Operating constraints

Read the repo router, intentional quirks, migration and release instructions before editing. Declare the task, use a current isolated worktree and a PR to main. Oracle's own brain startup owns cmap migrations; the public schema has its own release path. If an object actually belongs to the shared company database, claim it in popcre/shared-db and use automatic promotion. No manual production writes, grants, schema toggles or generated migration edits. Do not publish raw data, employee questions, credentials, endpoints or private source names. If using a model, consult the repo's current evaluation rules first. Advisory review is optional.

## 12. Environment and access

GitHub source and issues are under u2giants/theoracle. Follow [access inventory](docs/agents/12-credentials-and-environment.md). Select the **current production** Oracle entry in the vibe_coding vault, never the retired project. Use the Supabase CLI Personal Access Token through protected injection for a read-only Oracle-scoped Supabase MCP session. Verify project identity against current production before every probe; the default MCP connection reached another project during investigation. GitHub and scoped MCP worked during planning; recheck at execution. Use existing authorized app QA access for employee proof; no account creation or permission adjustment. For local execution mirror Brain CI's disposable pgvector and FalkorDB versions and environment. Never point the test suite at a hosted production database.

## 13. Completion and rollback

Lead owns all four children through verification. Commit scoped changes, push, pass applicable checks, land via PR, verify serving image SHA or exact applied migration and record before/after evidence plus live proof on the same child. An evidence-backed decision to retain the existing implementation needs a benchmark and current live baseline. Code landed without live proof remains open. Update STATUS with a commit, CI run or reproducible verification artifact, then reconcile the handoff under the successor rule. Close the parent only after all children have evidence. Roll back search or batching through the previous verified image. Revert a harmful index or trigger change through an owning compensating migration preserving prior definitions. Recheck normal operations and access. Main unknowns are workload variability, trigger provenance and planner behavior at real scale; each phase defines the deciding measurement.

**Self-audit.** (1) A fresh lead can execute from §§2–5 and 9–13: source anchors, owners, environment, tests, release and fallback are explicit. (2) §§3–8 distinguish historical timings, absent provenance, current code, prior failures and deferred work; §9 supplies a decision rule for each unknown. (3) §§1, 8 and 13 prioritize source-backed answers and integrity even when a proposed optimization fails. Reciprocal handoff and child links are registered. Optional external fresh-reader pilot skipped.

```text
Lead launch: read STATUS, §1 and §§9–13, then open the first outstanding child. Re-read downstream phases at each cut. Own design, schema decisions, release and live proof. Delegate only §10's specified mechanical test runs; verify their evidence yourself. Your helper is your own tool's smaller model — Haiku (high effort) for Claude Opus, Luna (high) for Sol, GLM Flash for GLM MAX, Mimo Flash for Mimo Pro. Never a full-strength model. See https://github.com/popcre/ai-devops/blob/main/templates/system/model-tier-delegation.md. Accept finished work or an evidenced blocker; no helper design decisions, merges or posts. Take back ambiguous results or work stuck for 30 minutes. Verify quality, timing, migrations and live behavior; update the plan and same issue.
```
