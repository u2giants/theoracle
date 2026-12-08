---
summary: "Import relevant ClickUp pages, files and task fields, recover provable history, and verify cited Oracle answers."
kind: plan
status: open
read-when: planning or executing ClickUp content recovery for Oracle issue 768
---

# ClickUp content recovery and employee answers

## 1. Business goal and STATUS

Employees should be able to ask how an approval works, what a file actually requires, who the buyer is, and what happened to a sample. Oracle should answer from the original ClickUp evidence the employee may see, and identify exactly what is unknown. If a step conflicts with this goal, the goal wins — stop and flag it.

Start at step 1. Owner is the Oracle implementation lead on [#768](https://github.com/u2giants/theoracle/issues/768). [Session handoff](HANDOFF.d/2026-12-08T1915Z-edge-dev4-codex-clickup-content.md). The lead updates each row with a dated, reproducible test, commit or verification receipt. No implementation or deployment was performed by the planning session.

| Step | Status on 2026-12-08 | Evidence |
|---|---|---|
| 1. Freeze the evidence and answer key | Done | `brain/intake/clickup_inventory.py`, `test_inventory_*` (3 tests); private inventory (41 Docs, 22,552 tasks, 20 custom field IDs), 9-question baseline freeze |
| 2. Define visibility, identity and recovery state | Done | `brain/sql/065_clickup_content_recovery.sql`, `brain/visibility.py`, serving-route ACLs; `test_restricted_and_quarantined_visibility_across_serving_routes`, `test_revocation_removes_derived_evidence`, `test_provider_identity_convergence_and_parent_links` |
| 3. Collect Docs and nested pages | Done | `brain/intake/clickup_docs.py`; `test_docs_nested_cursor_edit`, `test_docs_denied_child`; live read-only scan matched 41 Docs / 29 readable / 60 pages / 12 HTTP 403 |
| 4. Inventory task, comment and page attachments | Done | `brain/intake/clickup_files.py`; `test_files_surfaces_and_parents`, `test_file_download_limits_and_redirects` across all 5 surfaces & multi-parent links |
| 5. Read files and cite the original evidence | Done | `brain/read/archive.py`, `detect.py`, `image.py`, `pdf.py`, `pipeline.py`; `test_reader_rejects_unsafe_files`, `test_visual_evidence_needs_anchor`, live 180 MB PDF + PSD/PNG check |
| 6. Decode missing task fields | Done | `brain/intake/clickup_fields.py`, `clickup.py`, `extract/structured.py`; `test_fields_typed_and_unresolved`; 33 live tasks across 6 lists spot-checked |
| 7. Route evidence into search and the Company Map | Done | `clean.py`, `gate.py`, `ingest.py`, `clickup_docs.py` (`source_role='reference'`), `test_clickup_routing_and_quoted_links` |
| 8. Recover the remaining task histories | Done | `brain/intake/clickup_history_recovery.py`, `test_history_recovery_preserves_uncertainty`; live read-only 873-task cohort audit found 312 tasks / 1,506 new `bulk_time_in_status` transitions, 0 newly complete |
| 9. Reconcile a bounded pilot and prove repeatability | Done | Isolated pilot on `brain_test_768` verified 429 interrupt/resume, unchanged repeat, child-page edit, revocation, `read_source` chunking & 0 duplicate active versions |
| 10. Backfill and keep changes current | In progress | Code & admin endpoints implemented (`collect.py`, `api/intake.py`, `test_content_recovery_admin_endpoints`, `test_content_resume_and_noop`); pending deploy & live backfill |
| 11. Verify employee answers and release | Open | Synthetic `/answer` test `test_clickup_answer_requires_matching_source` passed; pending post-deploy live employee `/answer` proof against baseline key |

## 2. Application

POP Creations employees use The Oracle to search business records and understand relationships and workflows. Source text is split into passages, checked for relevance, and used in search or the Company Map. Relationships must retain exact source evidence. The Next.js web app runs on Vercel, the Python brain runs on Coolify, and Supabase holds source records. Work in u2giants/theoracle from current upstream main. See [release policy](docs/agents/13-deployment.md) and [intake plan](plan_pm_message_intake.md).

## 3. Trigger and reproduction

On Dec 8 a read-only workspace check enumerated 41 accessible current Docs and zero archived Docs. Two nonempty operating-process pages covered orders, approvals, inspection and shipping. Of 32 tasks sampled from the first workspace results, 15 carried 51 attachments (32 PNG, 12 PDF, three ZIP, two PSD, two Keynote). This proves enumeration for that sample. It does not prove every byte downloads, every file is relevant, or that the sample represents the workspace. In 100 listed tasks, sample-request values appeared 34 times, retailer and buyer three times each. An independently uploaded copy could already exist. Validate what Oracle can cite as ClickUp evidence before claiming missing knowledge.

Reproduce privately with the existing account: enumerate [workspace Docs](https://developer.clickup.com/reference/searchdocspublic) and pages, then list tasks including closed and subtasks, get individual task details and compare populated fields and attachment descriptors with the text produced by task_items. Do not put real titles, people, screenshots, URLs with tokens or excerpts on GitHub. Publish aggregate evidence only.

## 4. Scope

Cover accessible current and archived Docs, nested pages, relevant task/comment/Doc files and file-valued custom fields, populated business fields, independently provable history and ongoing edits/deletions. Preserve task and page context and citations. Inspect linked external files only through existing authorized readers and visibility rules. Inventory other encountered locations or formats before calling coverage complete.

Outside scope: changing ClickUp records, expanding access, naming former staff by inference, reprocessing unrelated sources, creating a second company graph, or solving unrelated Oracle release or sign-in incidents. Independent uploads may corroborate a fact but do not prove this import works.

## 5. Existing implementation

Baseline dbe19511556b on main. Paths below are relative to apps/brain/brain unless marked otherwise. intake/clickup.py:62 renders six header fields; :103 emits header, text description and comment text with raw payload; :241 pages tasks including archived; :273 skips unchanged tasks based on task update time. A comment read failure can yield an empty list. intake/collect.py:536 runs collection; intake/ingest.py:390 promotes staged messages; read/pipeline.py:60 and :137 dispatch formats and persist read results. extract/structured.py:255 handles task headers, intake/retract.py:133 and :281 handle source/item retirement, intake/clickup_projection.py:1424 projects activity. See [production read verification](docs/verification/2026-12-07-clickup-read-and-path-proof.md). These are reuse points, not evidence that pages or file bytes have been indexed.

## 6. Findings

The current collector delivers a task's basic header and comment text. File bytes and separate Doc pages never enter this route. A populated raw custom field can be invisible to retrieval. Task update dates are insufficient for a new import version or an independently edited child. Provider visibility and file decoding still require individual proof.

History has a different failure mode. The initial [Dec 4 census](docs/verification/2026-12-04-clickup-activity-import-verification.md) was superseded by the [retry breakdown](https://github.com/u2giants/theoracle/issues/768#issuecomment-7420369381) and [closeout](HANDOFF.d/2026-12-06T1920Z-edge-dev3-claude-clickup-flow-768.md). Of 22,544 attempted, 21,677 complete; 114,844 eligible stored activities matched; 57 ambiguous observations held. Of 867 incomplete: 354 lack creation at the oldest visible event, 107 stopped before the boundary, 53 show creation without a verified boundary, 152 older observations failed reproduction, 173 have unresolved layout/time/actor, five lack verifiable creation or structure, two have relative-only times, 21 timed out. Later projection counts use different populations. Never subtract across these populations.

## 7. Rejected approaches

Repeating the old full crawl already exhausted priority retries and does not supply absent source evidence. An event at the creation minute alone does not prove complete history. Saving filenames, OCR guesses, raw JSON or a single generic summary does not produce attributable answers. Flattening dropdown IDs or label-only joins can connect the wrong customer or employee. Mass-deleting children after a partial scan loses valid evidence. Sending every attachment through an expensive reader before checking identity, visibility, duplicates and format wastes capacity and can widen access.

## 8. Decisions

Locked Dec 8: preserve originals, anchors, permissions, exact evidence, uncertainty and reversible scoped imports. Use existing readers and evaluation routes first. Never drop routine item-level evidence merely because it does not describe company policy. Preserve meaningful short field values. Keep full passage text private. Quality before price applies. Open engineering choices: chunk size based on citation fidelity, reader/conversion choice per observed format and safe runtime, batch sizes from measured throughput. If evidence or rights cannot be verified, keep an explicit exception and continue independent work.

## 9. Execution

Dependencies are identified below. Across all phases, persist progress per source, cap any wait at 30 minutes, honor provider retry instructions by yielding and resuming eligible work, and never advance a failed partition. A resolved item holds nothing. At each phase boundary use fresh-session guidance as needed and reread downstream steps against current main.

### Phase A — establish a measurable baseline

1. **Freeze the evidence and answer key** (lead-only, privacy and evaluation judgment; first). At intake/clickup.py:241 reuse paging for current/archived tasks and subtasks. Add a private counts-only inventory entry point alongside clickup.py. Enumerate all accessible Docs/pages and attachment surfaces, including replies, inline embeds and structured file fields where supported. Record stable IDs and parent IDs privately. Separate accessible, forbidden, partial, duplicate, irrelevant and unsupported; unknown is distinct from zero. Compare with existing source/chunk origins and hashes, and flag other-origin matches. Read the prior private census location from #768's signed receipts. Freeze held-out business questions and expected primary-source anchors before development; run them through the normal answer route and preserve baseline responses privately. **Gate:** each source class has a denominator or explicit limitation, a rerunnable inventory, and baseline answers for every question in step 11.

2. **Define visibility, identity and recovery state** (lead-only, authorization and data contract; after 1). Trace intake/collect.py, intake/retract.py, api/answer.py and answer/answer.py for the actual rights enforced at serving time. Independently authorize each page/file and audience, including derivatives, citations, cached answers and the graph. If narrower access cannot be preserved, quarantine that item before processing for shared use. Key sources by workspace, type, provider ID and version/hash; keep distinct parent links even for identical bytes. Reuse existing source and job state; add only missing durable state through the owning migration path. **Gate:** a restricted fixture cannot surface to an unauthorized user through any serving route, and replay/parallel workers converge to one active version per source.

### Phase B — independent collection paths

3. **Collect Docs and nested pages** (helper-ok, bounded adapter; after 2; stop for lead if rights or parent identities are absent). Implement intake/clickup_docs.py beside clickup.py using paged workspace Docs, document page listing, recursive page IDs and page reads. Preserve hierarchy, source link, headings, lists, tables, author/date when supplied and referenced media. A blank container may have nonblank descendants. Distinguish destructive change from an interrupted or denied scan; capture changed/deleted/archived pages without resurrecting suppressed material. **Gate:** test_docs_nested_cursor_edit and test_docs_denied_child in step 10 pass, and accessible pilot page counts match ClickUp.

4. **Inventory attachments** (helper-ok, bounded metadata adapter; after 2, parallel with 3 and 6; stop on new location, rights or host ambiguity). In intake/clickup_files.py and clickup.py:103, discover attachments from task details, structured comment segments and replies, page embeds and file fields. Follow provider pagination. Consult [attachment listing](https://developer.clickup.com/reference/getparententityattachments) and [task details](https://developer.clickup.com/reference/gettask). A task response omits attached Docs; collect those via step 3. Associate attachments with all witnessed parents; mark absent linkage unknown. Use permanent locators to refresh expiring download URLs. **Gate:** test_files_surfaces_and_parents passes and counts reconcile across each sampled surface with a private manual check.

5. **Read files and cite originals** (lead-only, untrusted files and reader quality; after 2 and 4). Route through read/detect.py, read/pdf.py, read/image.py, read/office.py and read/pipeline.py:60. Verify signed delivery and byte access separately, enforce destination and redirect policy, never forward the ClickUp token to file hosts, enforce size/page/pixel/archive limits and isolate parsing. Prefer native text; apply existing image reading to scans/designs only within approved permissions. Preserve original and page/slide/image coordinates, tables and units. Inspect ZIP members safely in isolation; assess Keynote/PSD previews or trusted conversion against originals. Visible text can support a quote; visual conclusions must be labeled and independently checked. Review representative private files for business facts, decorative imagery and uncertainty. If a relevant format fails, try a safe alternative and record its uncovered count. **Gate:** a human-readable reference for each observed type is recovered faithfully or its actual limitation documented; no invented quotes; adversarial file tests pass.

6. **Decode task fields** (helper-ok, bounded renderer; after 2; stop on unclear field semantics). Extend intake/clickup.py:62 and extract/structured.py:255 using stable field IDs, type definitions and source labels. Inventory all populated field types across lists. Resolve dropdowns and multiselect options, people, dates with source timezone/precision, text, counts, checkboxes and relationships. Preserve false, zero, unset, deleted options, original IDs and label changes distinctly. Start with sample request, customer/retailer and buyer. Treat a buyer label as a role/value until a unique identity is supported. **Gate:** test_fields_typed_and_unresolved passes plus comparison with source values in at least two lists, or document if only one list has the field.

### Phase C — make the evidence usable and recover history

7. **Route into search and relationships** (lead-only, controls business meaning; after 3–6). In intake/clean.py, intake/gate.py, intake/ingest.py:390 and extract/structured.py:255, index relevant pages, files and fields as individually attributable sources with task context. Exclude duplicate boilerplate and machine notices, retain operational details for item lookup, promote supported reusable process knowledge to the graph. Separate documented procedures from events actually observed. Tie task, buyer, retailer, sample, file and approval together only on witnessed identities/quotes; prevent duplicate relationships on reruns. Validate permissions at retrieval and answer composition. **Gate:** test_clickup_routing_and_quoted_links passes and private spot checks recover exact anchors for routine and reusable content.

8. **Recover history** (lead-only, evidence judgment; after 1; may proceed alongside steps 2–7 on separate files). Start with intake/clickup_path.py, intake/clickup_projection.py:1424 and the private capture inventory referenced by #768. Reconcile task IDs and eight reason buckets against the last signed cohort. Retry the 21 timeouts and 107 interrupted reads with checkpoints; inspect the 53 uncertain boundaries and 152 nonrepeatable observations against independent official exports, retained captures and permitted source views. Fix verified layout/time parsing with fixtures, then replay the 173+5+2 cases. For the 354 missing creation records, seek corroborating source evidence only. Preserve unknown actor/time/ordering separately. Never turn an inferred event into observed history. Preserve the 57 held observations until individually resolved. Use official access or already permitted source views only. **Gate:** test_history_recovery_preserves_uncertainty passes; publish the before/after fixed cohort, additional verified events, newly complete histories, unchanged histories, exclusions and evidence per residual reason. No percentage target permits manufactured completeness. Stop after all feasible sources and distinct recovery measures are exhausted with receipts.

9. **Reconcile a bounded pilot** (lead-only, acceptance and cost; after 7; history pilot after 8). Run the normal intake/collect.py:536 → intake/ingest.py:390 → read/pipeline.py:137 path in an isolated environment. Include each type, empty/restricted records, duplicates and at least one independently edited child. Interrupt and rerun, then repeat unchanged. Compare source versus indexed counts, source excerpts, mapped fields, access, processing costs and failures by reason; raw files may already exist under another origin. **Gate:** zero unexplained discrepancies, duplicate active versions, or unsupported accepted facts. Genuine exceptions have recoverable state and reason. Receipt includes measured units/time/cost for remaining work.

### Phase D — release and prove the answers

10. **Backfill and keep current** (lead-only, production scope; after 9). Update intake/collect.py:536 and intake/retract.py:281 with independently checkpointed Docs/files/field-version lanes or equivalent existing partitions. Scope reprocessing to affected records even if task updated time has not changed. Detect removals after authoritative evidence, quarantine revoked access promptly; suppress stale quotes/relations and preserve siblings. Deploy via normal image release, start a bounded canary, then resumable batches. Keep continuous collection running without starving other sources. **Gate:** reconcile accessible inventory by status, every held item has an owner/reason, no orphaned parent links; prove an ordinary change, a revocation and a second no-change sweep using permitted fixtures. Do not modify live ClickUp for a test.

11. **Verify employee answers** (lead-only, independent live proof; after 8 and 10). Run the frozen questions using the employee-facing Oracle Ask experience and its normal answer service (api/answer.py, eval/run.py). Include an instruction unique to a Doc page, an attachment-only fact with page/image anchor, a buyer/retailer/sample-request lookup, a cross-source handoff, a recovered transition if available, and an unprovable transition. Include denied and misleading near-duplicate cases. A reviewer compares each answer to the original, date, role and parent task. Open each citation under the tested user's rights. Compare before/after, and run unchanged control questions. **Gate:** every positive case returns the right fact and supporting evidence; every unknown/denied case avoids disclosure and invention. If no historical event can be recovered, verify a known partial history identifies its exact gap and report zero recovered. Preserve redacted proof and repeat after final deployment. Source counts alone cannot close the issue.

## 10. Test contract and adversarial cases

Run from apps/brain: `uv sync`, `uv run ruff check .`, `uv run pytest`. Keep existing tests/test_intake_clickup.py, test_clickup_path.py and test_clickup_projection.py green. Place the following named tests under apps/brain/tests/test_clickup_content.py (or split by adapter when development overlaps). Use synthetic fixtures in Git and private examples for live checks.

| Input or operation | Difficult or hostile case | Required test |
|---|---|---|
| Docs lists/pages | Repeated cursor, blank parent, changed child, broken pagination | test_docs_nested_cursor_edit |
| Doc and child ACLs | Private child of a public parent, revoked page | test_docs_denied_child |
| Task/comment/reply/page/file field | Duplicate file and two distinct parents; missing page | test_files_surfaces_and_parents |
| File delivery | Expired URL, cross-host redirect, internal destination, oversized stream | test_file_download_limits_and_redirects |
| File bodies/archives | Mismatched type, huge image, encrypted PDF, nested ZIP, traversal member | test_reader_rejects_unsafe_files |
| Scans, designs and slides | Wrong OCR unit, unreadable fine print, low fidelity preview | test_visual_evidence_needs_anchor |
| Fields | Zero, false, cleared value, renamed option, ambiguous names | test_fields_typed_and_unresolved |
| Prose, tables and file text | Embedded instructions, boilerplate mixed with one useful exception | test_clickup_routing_and_quoted_links |
| Historical events | Relative time, duplicate, ambiguous actor and incomplete oldest boundary | test_history_recovery_preserves_uncertainty |
| Job state | Rate limit mid-page, crash after write, concurrent replay, stale task timestamp | test_content_resume_and_noop |
| Retrieval and lifecycle | Withheld sibling, revoked evidence and previously cached answer | test_revocation_removes_derived_evidence |
| Employee questions | Wrong same-name file, uncited assertion, inaccessible evidence | test_clickup_answer_requires_matching_source |

## 11. Operating constraints

Use isolated upstream worktrees, declare task class and recheck before protected actions. Read AGENTS.md and the release policy first. Before production or database work read the standing rules and use the applicable database skills. Keep shared structures in popcre/shared-db under its promotion rules; Oracle-private cmap uses its existing app-owned migration path. No manual production SQL writes. Use stable source IDs and exact quotes. No write-back to ClickUp, access expansion, or private material in the public repository. Check active ownership on #768 before live recovery or release. Apply the repo's current model evaluation policy before model calls, including the time-limited trial where applicable. Existing unrelated gaps never hold independent work.

## 12. Access and environment

GitHub CLI and ClickUp read access were verified on the planning machine. Resolve the ClickUp credential inside a protected process from 1Password vault vibe_coding, item “clickup.com API credentials”, field “api token”. The task API uses api.clickup.com/api/v2 and Docs use /api/v3/workspaces. Treat other provider routes and rights as unverified until step 1. See [environment guide](docs/agents/12-credentials-and-environment.md) for runtime access. Use the authenticated Oracle web deployment and Coolify oracle-brain environment from the current release record. From apps/brain, use the project environment and `uv run python -m brain` against isolated services; use the CI commands in §10. For live proof use existing authorized employee and restricted test identities. Never substitute an administrator-only answer for employee proof.

## 13. Completion, risks and rollback

- [ ] Source inventory reconciles separately for Docs/pages, attachment occurrences/unique files, typed field values and fixed-cohort histories. Any inaccessible, irrelevant or unreadable material is quantified by reason. A missing baseline cannot be reported as zero.
- [ ] Keep code, regression tests and aggregate verification receipts in scoped commits, push, pass CI, merge through a PR, verify the deployed SHA, and capture the actual employee answers under §9. Do not close on a merge or count alone.
- [ ] Preserve new-source provenance, historical boundaries, current visibility and changelog on every path. Check the next scheduled run and employee citations after release. Keep incomplete acceptance as “live proof” on #768 and name the implementation lead.
- [ ] If a canary leaks access, misattributes facts or causes operational regressions, stop affected new intake, quarantine its additions, invalidate derivatives and restore the prior image using the release policy. Preserve raw evidence and earlier working feeds. Reconcile before resuming. If some files cannot be safely decoded or histories independently proved, document remaining business questions, evidence attempted and affected population.
- [ ] Update STATUS and the durable proof on each phase; retire the linked handoff only under the successor rule. Other work on #768 can remain open after this scope is accepted.

**Self-audit.** (1) Can a new lead execute without chat? §§2–6, 9–12 identify the baseline, owners, data paths, dependencies, tests, access and live receipts. (2) Is the reasoning retained? §§3, 6–8 separate sampled metadata from readable bytes, raw fields from searchable facts and ambiguous history from missing imports. The audit added explicit coverage for comment replies and independently edited children. (3) Can the goal guide a changed implementation? §§1, 9 and 13 resolve tradeoffs by asking whether a permitted employee gets the correct, attributable answer. All 13 sections, trust-boundary tests, status rows and reciprocal handoff links checked; optional external fresh-reader pilot skipped.

```text
Execute the ClickUp content recovery plan in u2giants/theoracle. Read AGENTS.md, this plan's STATUS and its linked handoff first. Coordinate on #768. Do steps 1–2 yourself; dispatch 3, 4 and 6 to helpers only with their specified gates and stop triggers. Own 5 and 7–11, including all permissions, history judgments, release, reconciliation and employee-answer proof. Begin 8 after 1 where it can proceed independently. Reread downstream phases at every cut. Your helper is your own tool's smaller model — Haiku (high effort) for Claude Opus, Luna (high) for Sol, GLM Flash for GLM MAX, Mimo Flash for Mimo Pro. Never a full-strength model. See https://github.com/popcre/ai-devops/blob/main/templates/system/model-tier-delegation.md. Helpers return finished work or a blocker with evidence; no design decisions, merges or posts. They stop at the listed triggers. Take back work after 30 minutes stuck. Run the tests, access checks, source comparisons, and live questions yourself. Record remaining exceptions on the same issue.
```
