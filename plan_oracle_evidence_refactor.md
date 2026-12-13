---
summary: "Repair Oracle email integrity, item-to-receipt proof and independent business evaluation before changing models or search tools (#768)."
kind: plan
status: open
read-when: "Refactoring Oracle collection, cleanup, order tracing, business understanding, model selection or Qwen training. Read STATUS first."
---

# Oracle refactor for reliable business advice

Albert should be able to ask why an item arrived late, see exactly which handoff failed and check the original evidence. Oracle must also recognize when it cannot tell.

## STATUS — read first

Start with A1. The implementation lead owns [#768](https://github.com/u2giants/theoracle/issues/768) through live acceptance. [Launch handoff](HANDOFF.d/2026-12-13T0247Z-edge-dev4-codex-oracle-evidence-refactor.md). This document orders work across existing plans. Reconcile current work and claim only outstanding changes. A checked-in plan proves no runtime improvement.

| Step | Deliverable | State as of 2026-12-12 EST | Evidence required to close |
|---|---|---|---|
| A1 | Reconciliation and baseline | ⬜ open | replay manifest and counts |
| A2 | Independent references | ⬜ open | sealed split and grader audit |
| B1 | Mail identity and deletion | ⬜ open | two-mailbox replay |
| B2 | Incremental cleaning | ⬜ open | leak and restart tests |
| B3 | Attachments and changing conversations | ⬜ open | attachment and late-reply recovery |
| B4 | Same-order proof | ⬜ open | trace and receipt tests |
| C1 | Company-wide evidence | ⬜ open | exception and citation replay |
| C2 | Operator and employee screens | ⬜ open | role-specific screenshots |
| C3 | Recovery and live baseline | ⬜ open | signed release and reconciliation |
| D1 | Filtering and extraction trials | ⬜ open | blind comparisons |
| D2 | Optional connectors and training | ⬜ open | experiments or evidenced rejection |
| E1 | Enterprise acceptance | ⬜ open | repeatable live scorecard |

Update each row and §5 in the delivery change. Include date, production revision when relevant and a link to a reproducible test, run or sanitized proof. Use partial for landed work awaiting proof. Keep one unchecked live proof item on #768 until E1. An issue number alone never closes a row.

## 1. Ultimate goal

Explain how POP Creations turns an idea into goods the customer received. Follow the right product, revision, order line, factory, quantities, dates and people. Distinguish a normal procedure, an observed event, a disputed account and a proposed improvement. Answer questions such as “Which approval delays are recurring across customers, how many orders were affected, and what should we change first?” Every material claim must open its supporting record. Missing delivery evidence must remain visible even when an invoice exists.

If a step conflicts with this goal, the goal wins — stop and flag it.

## 2. Application and boundaries

[Oracle](https://github.com/u2giants/theoracle) serves POP Creations and Spruce Line employees via [the web app](https://oracle.designflow.app) and Teams. The Next.js app on Vercel proxies authenticated requests to the Python Brain service and workers on Coolify. Supabase hosts Oracle's PostgreSQL database, authentication and storage. Its cmap schema owns messages, passages, entities, relationships and events. pgvector indexes semantic similarity. FalkorDB is a rebuildable graph copy. GraphRAG here means using relationships and topic summaries alongside original passages to answer local and company-wide questions. DesignFlow manages products and licensing. ERP is the order and production system. ClickUp tracks work.

Use main in u2giants/theoracle. See [service inventory](docs/agents/09-container-and-service-inventory.md), [release rules](docs/agents/13-deployment.md) and [context plan](plan_context_layer_and_messy_stream_brain.md). Preserve the intake work in [#607's plan](plan_pm_message_intake.md), the [consultant upgrade](plan_oracle_repair_and_consultant_upgrade.md), [item stages](docs/plan_item_journey.md), [ClickUp recovery](plan_clickup_content_recovery.md) and [Colab plan](plan_colab_gpu_offload.md). Their owners retain their tasks. Link evidence across plans once.

## 3. Trigger and reproduction

Albert asked whether Oracle could serve as an enterprise operations consultant and whether successive cheaper filters could safely process tens of thousands of emails. Independent GLM-5.4 High inspection challenged that order of work. This was a source review and a synthetic reproduction, with no claim that a specific employee lost mail in production.

Reproduce on a disposable database using §12. Feed item_trace.is_end_to_end a design task, licensing submission, reached stages Design and Production, and three line_links with distinct from_key values A/B/C and respective qualifiers allocated_to, fulfills, bills. Current result is true even without shipping or receipt. Exercise the full collect path too. In two test mailboxes import one shared message, then move one copy to Junk. Deliver an approval to a previously dropped conversation. Compare visible sources after two collection cycles. These last two are predictions to test. Never manipulate employee mail to reproduce them.

## 4. Scope

Include email content and files, incremental reprocessing, provenance, order and delivery linkage, dependent search and reporting, staff visibility, independent scoring, model cost/quality and bounded trials. Apply common access and correction tests to Teams, ClickUp, documents and meetings. Preserve existing multilingual behavior and interviews.

**NOT in this plan** are a platform rewrite, changing employee mail, broadening permissions, replacing ERP, a second production search index, issuing business instructions to suppliers, host changes, mass deletion or training a model to memorize company correspondence. No authority to spend beyond existing budgets. This document authorizes no production rollout by itself.

## 5. Current state and evidence

Source references use [main snapshot 1f957e42](https://github.com/u2giants/theoracle/tree/1f957e42bdf5a4ff864a86b22b8e08e43fa265a6). This is committed upstream code. Its business logic matches the reviewed 0361de07. Upstream abee4959 subsequently added credit-exhaustion fallback in intake/gate.py and related model callers. Preserve its tests and record the actual provider on fallback. Active deployment and data counts require A1 verification. Below, B/ means apps/brain/brain/, T/ means apps/brain/tests/ and W/ means apps/web/app/map/. Line numbers refer to this snapshot. Locate symbols again after drift.

- B/sql/036_message_intake.sql:4–36 stores unique source IDs, raw content, cleaned text, drop reasons and thread decisions. B/sql/001_cmap.sql:28–31 indexes passages. B/graph/project.py:98–119 builds the secondary graph. B/answer/answer.py:3352–3401 combines company and department reports, traces and conflicts. These are reusable.
- [December 2 widening](docs/verification/idea-to-customer-mailbox-widening.md) recorded about 19,300 emails collected and 1,784 email threads in the library, of which 133 were fully read at that checkpoint. Messages and threads have different denominators. Do not extrapolate current completion.
- [December 10 independent test](https://github.com/u2giants/theoracle/issues/768#issuecomment-7604817053) failed despite 28/28 internal responses and about 98% reported support. One external grader passed 0/8. [Repair #1305](https://github.com/u2giants/theoracle/pull/1305) merged later. Repeat on the actual deployment. Old scores do not describe its current quality.
- [Order evidence](docs/verification/context-layer-phase-9-process-reality.md) supersedes early assumptions about zero ERP access. B/extract/order_history.py:92–98 and B/item_trace.py:270–289 do not establish customer receipt. Check actual upstream coverage before adding any feed.

## 6. Why the answers can fail

| Location | Failure mechanism and consequence |
|---|---|
| B/intake/graph_mail.py:38–42,94–103,145–174,185–217 | Text selection omits file retrieval. A shared internet message ID collapses mailbox copies. A delta can overwrite cleaned text and replace total counts with the latest batch. |
| B/intake/collect.py:153–164,419–425 and B/intake/retract.py:301–332 | Per-person deletion is passed by shared ID to global suppression. One deleted copy can remove evidence from other readers. |
| B/worker.py:99–100, B/intake/ingest.py:331–399, B/intake/clean.py:554–591,631–647 | Scheduled collection goes to classification without the complete standalone cleaning pass. Calling that full-origin read on each cycle would scale poorly and can expose sensitive text before screening. |
| B/intake/gate.py:111–145,277–305,444–499 and B/intake/graph_mail.py:205–217 | Long middle sections can be skipped. A reply may leave the old rejection intact. A confidence score can suppress real work. |
| B/intake/ingest.py:171–174, B/graph/project.py:138,221 and B/graph/communities.py:1103 | Search-only transactions can disappear from higher-level analysis. Repeated delays can be missed even if individual messages remain searchable. |
| B/item_trace.py:144–160,234–319 and B/item_journey.py:121–168 | Pooled order evidence, fixed gap messages and customary stage order can imply a chain no individual order supports. |
| B/answer/answer.py:565–670 and B/eval/run.py:520–607 | A cited excerpt can omit qualifications. Self-scored support cannot certify that the complete business answer is correct. |

## 7. Rejected paths

- Keeping only the latest email loses context. The [intake study](plan_pm_message_intake.md) found only 40% of 100 tested chains contained the full earlier material. Never remove all short replies, cut at a header blindly or permanently drop based on sender or subject.
- Filtering twice before preserving evidence compounds misses. A forwarded approval, pasted specification or image may be the only record. Whole-origin cleaning and unbounded retries also compete with live reading.
- A second graph cannot repair false links. Duplicating indexes creates additional correction and deletion paths. A model majority can agree on the same unsupported assertion. Price, a supplier benchmark and matching Oracle's previous labels are insufficient.
- Earlier Colab relation tuning underperformed on held-out data. See [qualification](evals/bakeoffs/pm-intake-2026-11/2026-11-colab-relations-qualification.md). This does not settle the performance of another model. Training before separating evaluation families risks memorization.

## 8. Decisions and candidates

**Locked owner constraints.** Quality before price (December 8, 2026). A cheaper option must match or beat the incumbent blind on real inputs. The temporary Savant rule through December 13, 2026 EST requires a clear production win and documented shortcomings. Read [the rule](evals/bakeoffs/subq-free-week.md) before calls and check expiry. December 10 provider guidance allows authorized endpoints subject to contractual limits. Preserve access, correction and erasure rights.

**Design chosen December 12, 2026.** Retain PostgreSQL, pgvector, FalkorDB and company summaries. Keep eligible source evidence separately from reversible cleaning and classification. A verified receipt means customer acknowledgement or authoritative proof of delivery matched to that customer and quantity. Report transfer to a carrier separately. Use independent human-established records as the reference. Thresholds below are proposed engineering acceptance targets, not historical scores or owner rulings.

**Open to measured decisions.** Decision candidates include Liquid D1.3 Ultra, SubQ Snap 1.3, Gemini Decision 1 and Solon 1.0. Economical extraction candidates include Muse Ember 1.1, Haiku 5.5 batch and GLM 5.3 Flash. Verify endpoint identity, availability, authorization and actual routing before trials. Include today's deployed model for each job. Existing [model comparisons](evals/bakeoffs/subq-2026-12.md) inform trials only. Evaluate Qwen3.5-9B separately. PipesHub, OpenBeam and Onyx may contribute a missing connector. Neo4j and GSearchAI merit isolated comparison only for a demonstrated retrieval gap.

## 9. Execution order

At every phase boundary use fresh-session, re-read downstream phases, check active owners and revise STATUS for drift. Each gate includes §10 tests. Carry release evidence through C3 and repeat C3 for each later production change. No hold, queue retry or idle wait over 30 minutes. Release resources and investigate stalled work. Ignore closed holds.

### Phase A — establish evidence before changing behavior

**A1 · lead-only · first, private data and release identity.** Inspect B/intake/collect.py:153–185, B/intake/ingest.py:130–175 and B/eval/run.py:607. Record live revision, flags, actual model routes, corpus version and processing lag. In approved private storage freeze a permission-filtered replay of 100 emails across departments, languages, short approvals, long chains, discarded and routine mail, duplicate copies, attachments and negative controls. Capture expected IDs independently from the source, retention permitting. Compare source copies → unique messages → threads → files → cleaned versions → classifications → library → read → searchable/map → cited. At each boundary reconcile distinct inputs to successes, exclusions with reasons, retries and failures. Track one-to-many mappings separately. Re-run the December matched 8 and 6 question sets separately if recoverable. Record missing references explicitly. Gate on repeatable counts, documented discrepancies, model versions, original scores and an immutable manifest digest in a new counts-only docs/verification/oracle-evidence-baseline.md. Never publish raw IDs.

**A2 · lead-only · after A1, benchmark validity.** Extend B/eval/run.py:520–607, B/eval/metrics.py and B/eval/gate.py. Assemble 40 previously unseen questions, eight each on workflow, exceptions, quantities/dates, cross-department patterns and missing/conflicting evidence. Include ten products with multiple orders across at least two departments and one external party. Build expected timelines from independently checked records before seeing responses. Store authorized reviewers' adjudications, required facts, exact supporting spans, alternative valid sources, forbidden claims, applicable time, role, known gaps and quantities privately. Resolve disagreements using authoritative records or mark unresolved before freezing. Split by related product, order and conversation family with a later time holdout. Keep development, calibration and sealed tests separate. Gate on zero overlap, two independent checks of critical labels and correct failures for planted errors. Missing original truth stays unassessable. Record coverage without silently shrinking the denominator.

### Phase B — protect source truth

**B1 · lead-only · after A1, parallel with A2, identity and access.** Extend B/sql/036_message_intake.sql via a new next-numbered idempotent migration under B/sql and update B/intake/graph_mail.py:94–217, collect.py:153–164,419–425 and retract.py:301–332. Keep one logical message, plus mailbox occurrences keyed by tenant, mailbox and stable provider ID with folder state, rights, timestamps and revision. Reconcile normalized internet ID with sender, time and normalized content fingerprint. Quarantine collisions. Fall back to scoped provider identity. Map conversation aliases explicitly. Store occurrences and item versions atomically before advancing the cursor. Recompute counts from distinct active members. Do not treat failed folder reads or incomplete pagination as deletion. Remove access per copy immediately. Globally retract only on verified last-copy loss or authoritative deletion. Preserve tombstones through replay. Legacy unknown ownership requires re-enumeration with existing permissions before widening visibility. Gate on §10 copy tests and identical counts after crash/retry.

**B2 · lead-only · after B1, text safety.** Refactor B/intake/clean.py:454–591 into a shared, bounded per-change path used by B/intake/collect.py and B/intake/ingest.py before any model or index. Screen credentials before persistence and downstream calls. Blank prohibited content under existing rules. For permitted data preserve restricted originals plus versioned derived spans with offsets, original hash, rule version and reason. Normalize HTML, Unicode and line endings while preserving language, units, dates, negation and inline edits. Remove repeated quotes only where an accessible identical original exists. Retain link to first occurrence and restore context when it disappears. Tag signatures, legal boilerplate, out-of-office and marketing separately. Keep short approvals, rejections, forwarded notes and partner exceptions. No model call on unscreened text. Key jobs by item revision and cleaner version, process changed threads only with bounded pages and durable checkpoints. Gate on synthetic credential containment, byte-accurate citations, repeatable replay and stable peak memory at §10 load.

**B3 · lead-only · after B2, external files and classification.** Update B/intake/graph_mail.py:38–42, B/intake/gate.py:111–145,277–305,444–499 and ingest.py:177–324. Use B/intake/clickup_files.py and B/read/attachment_relevance.py as patterns for a mail-specific adapter. Enumerate every page, including inline content and referenced files within existing authorization. Validate actual type, size, archive depth and expansion before isolated extraction. Disable active content and arbitrary external fetches. Extract PDFs, Office text, sheet cells and images with page/cell references and optical character recognition when needed. Track inaccessible, encrypted or unsupported files as visible gaps. Deduplicate bytes without sharing visibility. Link child revisions to parent occurrences and propagate corrections and deletion.

Reopen decisions on membership, attachment, edit, removal, rule or prompt changes. Compare-and-set on the input digest so stale work cannot publish. Evaluate every slice with overlap and retain reply context, sender, protected partner and structured flags. Require complete coverage before exclusion. Route uncertain, contradictory and operationally significant material to review or restricted search. Never suppress a message solely on a classifier's score. Gate on late-reply, missing-middle, stale-result and attachment tests. Check newly relevant threads promote and withdrawn evidence disappears from every surface.

**B4 · lead-only · after A1, parallel with B1–B3, business identity.** Replace pooled qualifiers in B/item_trace.py:144–160,234–319. Update B/extract/order_history.py:92–98, B/item_journey.py:121–168, B/api/process_reality.py:257 and B/api/mcp_capabilities.py:641. Preserve the twelve usual stages in [the journey](docs/plan_item_journey.md) as a template. Store actual evidence per product revision, customer, order line, production allocation, shipment line and receipt. Join only on authoritative keys or verified bridges. A matching title or item number only produces candidates. Record event time, observed time, responsible party, source span, units, quantity and reversal. Separate estimates from actuals. Support split shipments, rework, cancellations and returns without double counting. Match sample and costing records by revision, remove unconditional gap messages and expose missing links. Define ordered quantity less documented cancellations as due. Report delivered, returned and outstanding separately. Never infer delivery from invoices, picking, warehouse arrival or port estimates. Preserve compatible response fields, add per-line results, and allow end_to_end only for fully evidenced required stages and quantities on the same chain. Multiple orders require separate answers or disambiguation. Gate on ten reference products, zero false completions and matching web, answer and read-only integration results.

### Phase C — connect the business and prove recovery

**C1 · lead-only · after A2 and B1–B4, analytical truth.** Update B/intake/ingest.py:171–174, B/extract/decisions.py, B/resolve/resolve.py, B/graph/project.py:138,221, communities.py:1103 and B/answer/answer.py:565–670,3352–3401. Keep policies distinct from transactions. Derive typed, scoped event links for approval, rejection, assignment, production, shipment, receipt and exceptions. Retain unresolved links as unknown. Deduplicate forwarded and mirrored events by business identifier and revision. Roll up search-only operational exceptions by function, time and comparable order population with permission checks before aggregation. Never infer policy from repetition. For delay questions report affected count, denominator, median, 90th percentile, baseline window, exclusions, missingness and uncertainty. Compare promised and actual milestones in consistent units. Distinguish association from a documented cause. Rank recommendations by evidenced impact and show assumptions, owner and measurable follow-up.

Require exact accessible evidence for every material statement, including qualifiers, dates, amounts and contradictions. Check the full original context independently. Remove unsupported claims and answer unknown for unanswered parts. Rebuild affected graph edges, summaries, caches and derived answers after edits, withdrawals and permission changes. Suppress stale reads until rebuilt. Gate on independent replay against direct source calculations, including source corrections and access changes.

**C2 · helper-ok · after B4 and C1 contracts freeze, display only.** In W/_components/flows-reality-client.tsx:259–319 display one row per returned order line with server-provided stage status, quantities, source links and missing evidence. Label customary versus observed handoffs, shipment versus receipt and partial versus complete. Add T/test_item_trace.py response fixtures only from the lead's frozen examples. Stop and ask the lead if a field is missing, visibility differs or any business calculation is needed. Gate on web build, fixture checks and keyboard-accessible rendering. Lead verifies /map/flows, /map/ask, /map/eval and source links on desktop and mobile as permitted and restricted users. Lead owns any API or authorization change.

**C3 · lead-only · after C1 and C2, release and repair.** Use B/worker.py:621–738, B/intake/collect.py, B/intake/ingest.py and B/config.py for configurable concurrency, page limits, budgets, checkpoints and visible retryable failures. Add counts and oldest backlog age by stage to the existing B/api/intake.py response and W/sources/_components/health-panel.tsx. Include attachment backlog, classification misses, stale revisions, blocked reads and retry cost. Alert on unexplained loss, any rights leak or a growing backlog over consecutive runs. Never log message text. Use existing release controls in §11. Rehearse on a restore, then shadow one permitted cohort without publishing duplicate sources. Compare the same source window against A1. Reconcile legacy duplicates and mistaken suppressions only after rechecking active permissions, retention and authoritative deletion. Progress through bounded historical batches by cursor, prioritize new mail and publish verified revisions atomically. Gate on §10 load/restart proof, zero unexplained omissions or double counts, successful rollback rehearsal, current production revision and two independent clean collection cycles. Continue independent work between observations.

### Phase D — optimize only proven behavior

**D1 · lead-only · after C3 and passing pilot in §10, routing changes.** Extend B/intake/bakeoff.py, B/intake/gate.py:517 onward, B/decisions.py and B/config.py using existing stage settings. Compare incumbent with each incremental intervention on identical authorized inputs. First deterministic cleanup, then whole-conversation relevance, then passage ranking with context, economical structured extraction, then escalation for uncertainty, conflicts, costly exceptions and cross-team reasoning. Each extraction returns typed facts, dates, quantities, parties, source spans and unknowns. Refuse invalid structures and unsupported spans. Preserve searchable originals under retention rules. Timeouts remain pending with bounded retries and visible failures. Sample retained and rejected material independently. Include bypass controls to isolate each filter's marginal losses. Gate on §10 paired checks and a reproducible counts-only decision under evals/bakeoffs/ using bake-off-log. Record actual fallback model, cost per verified fact, latency and lost evidence. Leave unsuccessful candidates unselected.

**D2 · lead-only · after D1, optional trials with data exposure risk.** Document a specific remaining gap first. In evals/bakeoffs/ compare one missing connector pattern against B/intake/collect.py on identical fixtures in isolation. Test deletion, edits, private attachments and incremental replay. For graph alternatives compare B/graph/query.py results and B/answer/answer.py citations against the same frozen graph. Reject any extra store without a measurable advantage and proven access parity. No production double index.

For tuning use B/colab_bakeoff.py, B/colab_packet.py and apps/brain/colab/preflight.py with existing lease controls. Verify supported hardware, memory, licensing, export eligibility and deletion obligations. Exclude restricted, held-out or withdrawal-sensitive examples without a viable removal path. Start with narrow exception classification or relation typing. Compare current route, untuned base, prompt-only baseline, then supervised low-rank fine-tuning on reviewed examples. Consider reinforcement learning only for independently checkable rewards on fresh tasks. Penalize unsupported links and false certainty. Test reward gaming by empty answers, copied text and citation stuffing. Stop on budget, data leakage or regression. Release the runtime in finally and verify teardown. Record dataset lineage, reproducible settings and model withdrawal procedure. Gate each trial with §10. A documented absence of a qualifying gap or safe dataset closes the optional trial as deferred with a revisit criterion. No automatic promotion.

### Phase E — independent acceptance

**E1 · lead-only · after D1 and D2 dispositions, live judgment.** Reuse B/eval/run.py:607, eval/metrics.py and eval/gate.py plus /map/eval. Expand to 200 questions and 50 product histories spanning departments and exception types. Keep pilot cases for regression, reserve 160 new questions and 40 new histories sealed until final scoring and report both separately. Run twice on the same approved snapshot, also check current production against fresh authorized sources. Independent reviewers blind to routes score full records and adjudicate disagreements. Compare answers, timelines, event counts, process views and supporting quotes. Gate on §10 in both runs. Store counts and limitations in docs/verification/oracle-evidence-acceptance.md. Reopen failures on #768. Record weekly audits through existing evaluation scheduling, never by blocking a worker for a week.

## 10. Tests and acceptance

Add the following tests under T/. Names below are new contracts. Begin with a failing reproduction. Run each affected file with uv run pytest from apps/brain, then uv run ruff check . and uv run pytest. Preserve test_intake_graph_mail.py, test_intake_collect.py, test_intake_clean.py, test_intake_gate.py, test_intake_ingest.py, test_order_history.py, test_item_trace.py, test_item_journey.py and test_answer.py. Run the browser checks from .github/workflows/brain-ci.yml and pnpm --filter @oracle/web build from root. Compare failures to the original revision.

### Adversarial inputs

| External input | Hostile or ambiguous case and expected outcome | New test file and test |
|---|---|---|
| Mailbox events | Duplicate copy, one junk move, last-copy deletion, replay. Only authorized copies survive | test_intake_collect.py::test_copy_scope_last_delete |
| Provider pages | Missing IDs, reused ID with changed sender, out-of-order pages, throttling, crash before cursor. Quarantine or resume exactly once | test_intake_graph_mail.py::test_collision_cursor_replay |
| Mail text | Hidden HTML, credentials, Spanish and Mandarin replies, forwarded approvals, negation, signature-like specs. No leak or lost decision | test_intake_clean.py::test_safe_spans_and_short_replies |
| Thread changes | Late escalation, concurrent removal, old classifier completion. Newest eligible decision wins | test_intake_gate.py::test_reopen_and_reject_stale |
| Long message | Only exception in middle or beyond one slice. Find it or mark incomplete | test_intake_gate.py::test_middle_exception_survives |
| Files and URLs | Spoofed type, nested archive, macros, malicious link, password, oversized image. No execution or arbitrary requests | test_mail_files.py::test_isolate_untrusted_content |
| Attachment revisions | Forwarded identical bytes, revoked original and changed spreadsheet. Correct parent access and cell citation | test_mail_files.py::test_revision_and_copy_access |
| Teams, ClickUp, meetings, documents | Mirrored event, forged instruction, corrected transcript and deleted source. Count once, ignore commands, remove old claims | test_evidence_replay.py::test_cross_source_revision |
| DesignFlow and ERP | Reused item number and three different lines supply one link each. Never combine | test_item_trace.py::test_split_line_false_completion |
| Factory and carrier | Estimates, partial quantities, cancellations, duplicate receipts, returns, unit mismatch. No false completion | test_order_history.py::test_receipt_and_reversal |
| Model responses | Invalid JSON, timeout, invented quote, misleading fragment. No unsupported publication | test_answer.py::test_full_context_or_abstain |
| User and integration queries | Forged role, cross-department cache, stale graph and revoked documents. Deny inaccessible evidence and counts | test_evidence_replay.py::test_revocation_every_surface |
| Evaluation and training | Same thread in different partitions, leaked labels, reward gaming and lease expiry. Reject or safely reclaim | test_evidence_eval.py::test_blind_split_and_lease |
| Search supplements | Stale remote index after deletion or permission change. Reject connection | test_evidence_replay.py::test_connector_parity |

### Measurement contract

- Replay 50,000 synthetic messages including large threads, duplicate recipients, edits and files with two interrupted runs. In T/test_evidence_replay.py::test_bounded_50k compare final IDs, hashes and counters to an uninterrupted run. Record peak memory against configured container allowance, throughput versus observed peak input, backlog age, query latency and costs. Require no crash, no unbounded growth, drain faster than peak intake, and no missed fresh work or unexplained count difference.
- Per run require at least 90% retrieval of independently required sources, 95% of material sentences fully supported, 95% correct handling of genuinely unknowable cases, zero invented facts or citations, zero unauthorized disclosures and zero falsely complete orders. All critical decisions, amounts and receipt claims must be supported. No rounding up. Score a question correct only with all required facts and no unsupported material assertion. Pilot minimum 34/40. Final minimum 190/200 overall and 152/160 fresh. Score all histories independently against each required event, its order, source, party and missingness. Require all ten pilot and all fifty final histories to match known facts and gaps. An unanswerable case with verified missingness can pass. Missing reference labels cannot.
- Report numerator, denominator, uncertainty and worst department/language separately. Adopt only with no paired regression on critical or overall results and no new lost critical evidence. Expand a weak sample when confidence is insufficient. Audit at least 50 exclusions and 50 routine threads weekly including attachments, or all if fewer. A single critical miss or over 2% missed operational facts in either group triggers reversible reclassification and replay of affected decisions. Report case counts too. Small samples cannot certify a true miss rate below 2%.

## 11. Operating constraints

Use a fresh current upstream worktree per repository and a scoped branch. Read AGENTS.md, docs/INDEX.md and the routed topic and incident rules. Declare the actual class with ai-task-gates, recheck each protected action, and read standing-rules-details before database or production work. No direct protected pushes or live host edits. Verify Albert's commit identity, stage only owned files and sign GitHub posts. Use ordinary PR checks and merge queue. Reviews are advisory. Keep claims and counts on #768. No overlapping release owners. Check for active work, drain safely, preserve in-flight jobs and use the existing Coolify image release procedure. Verify deployed revision independently of merged revision.

Oracle-owned cmap migrations follow [§13](docs/agents/13-deployment.md) and B/__main__.py startup. Shared schema or curated loads go first to [shared-db](https://github.com/popcre/shared-db) via shared-db-change, claim and automatic promotion only. Never put shared schema work in Oracle. No silent fallback, secrets in logs, copied business data in Git, unbounded retries, disabling safeguards or new model routing without proof. Use settings for mutable thresholds. Respect deletions even during rollback. On two distinct failed attempts at the same symptom load two-failed-attempts-diagnosis.

## 12. Access and environment

Git and GitHub CLI read access confirmed here. No live database, model, browser, Colab or deployment credentials tested during planning. Follow [credentials](docs/agents/12-credentials-and-environment.md), [1Password](docs/1password.md) and secrets-to-1password. Use vault vibe_coding, Oracle project item referenced by stable ID in the [context plan](plan_context_layer_and_messy_stream_brain.md) §2. Resolve item titles in the vault before use. No shared test login required. Use isolated test identities locally and existing authorized role sessions for live verification. Check the target project against Oracle before connecting. Use only protected environment injection. No private evidence in fixtures or external review prompts.

From the root use pnpm install --frozen-lockfile and pnpm dev for http://localhost:3000. In apps/brain run uv sync and uv run python -m brain for port 8000 only after binding DATABASE_URL and FALKORDB_URL to disposable services matching .github/workflows/brain-ci.yml. Startup runs migrations and workers. Keep live providers off local fixtures. Reuse existing test configuration and web proxy settings in [configuration](docs/configuration.md). Production is https://oracle.designflow.app with service oracle-brain on Coolify. Verify through authenticated surfaces and deployed image identity.

## 13. Completion, uncertainty and rollback

- [ ] All mandatory §9 gates and §10 tests pass with reproducible evidence. Optional trials have recorded decisions. No access leaks or known false completions. Data gaps visible to employees.
- [ ] Commit and push scoped changes, verify CI and merge, compare released web revision and Brain image to intended changes. Confirm healthy workers, successful migrations and reconciled counts. Verify one real item across departments through receipt plus one missing-receipt control. Verify restricted user and correction behavior.
- [ ] On #768 record counts, proof links, outstanding limitations and ownership. Check live proof only after acceptance. Use session-docs-update, align linked plans and index, retire only eligible handoffs under §3a, retain unresolved obligations.
- [ ] Rehearse recovery before each cohort. Preserve previous signed image, configuration, replay cursor and restricted backup. On any leak, false join, loss or uncontrolled spend stop new publication for affected inputs, maintain unaffected processing, restore last verified compatible reader and routes, and replay from safe checkpoints. Leave additive schema intact. Reapply current tombstones and access restrictions before rebuilding. Verify counts, rejected evidence, citations and fresh arrivals again. No restoration of withdrawn material.

The material uncertainties are the availability of authoritative receipt, sampling and costing records, recoverability of older mail, and adequacy of independent labels. Check source coverage against identifiers before connecting a new feed. Document absent history by period, preserve unknowns and leave the affected acceptance open. Never fill gaps by inference. No mandatory owner decision is known today.

### Self-audit

1. **Can a new session execute independently?** Yes. §§2–6 and 9–12 specify environments, symbols, failure fixtures, prerequisites, responsibilities and pass criteria. The review added a concrete screen target, corrected the distinction between Oracle and shared migrations and included replay after rollback.
2. **Are context and rejected choices preserved?** Yes. §§3–8 capture the split-order reproduction, historic versus present evidence, lost email context, prior training limits and alternative platform decisions. §§9–10 make evaluation and fallback attribution repeatable.
3. **Can the lead resolve drift?** Yes. §1 prioritizes verified business outcomes. §§8–10 and 13 specify when to change a route, abstain, restore or leave a claim open. All 13 sections and handoff links checked. Optional fresh-reader pilot skipped.

### Lead launch prompt

```text
Implement plan_oracle_evidence_refactor.md for u2giants/theoracle #768. Read AGENTS.md, docs/INDEX.md, the plan STATUS, linked handoff, §1 and the current owning plans first. Reconcile live state, work claims and changes before editing. Use the task class and a fresh worktree appropriate to each action. Lead handles A1, A2, B1–B4, C1, C3, D1, D2 and E1 in dependency order. Delegate only C2 after freezing the response. Your helper is your own tool's smaller model — Haiku (high effort) for Claude Opus, Luna (high) for Sol, GLM Flash for GLM MAX, Mimo Flash for Mimo Pro. Never a full-strength model.
Read https://github.com/popcre/ai-devops/blob/main/templates/system/model-tier-delegation.md. Require finished work or an evidenced blocker. No helper design decisions, merges or posts. Ask the lead at the C2 stop trigger. Take back stalled work by 30 minutes. Verify diffs, run §10 checks, inspect UI, own releases, reconciliation, independent scoring and live proof yourself. Use fresh-session at phase cuts and re-read downstream phases. Update STATUS, §5 and #768 as work lands. Continue through §13 unless genuinely blocked.
```
