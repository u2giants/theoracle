---
summary: "How Oracle reads the POP Business Logic Library as policy knowledge with provenance and rule status; C1 work item (#768)."
kind: plan
status: current
read-when: "Adding business rules or policy knowledge to Oracle answers, or working on C1 'keep policies distinct from transactions'."
---

# POP business rules as Oracle policy knowledge

Owner gap raised 2026-12-13: Oracle does not ingest or use the POP Business Logic
Library. This document fixes the source of truth, the design and the
plan-ordered work item. It does not copy any rule.

## Source of truth (verified 2026-12-13)

- Canonical library: `popcre/shared-db` branch `main`, folder
  `docs/business-rules/` (README, `application-map.md` and about 20 topic files,
  for example `product-development-workflow.md`, `rfq-pricing.md`,
  `production-milestones-and-dates.md`, `samples-inventory-and-shipping.md`,
  `shipping-terms-and-delivery-responsibility.md`, `erp-orders-and-source-meaning*.md`,
  `licensing-master-data.md`). Owner rulings referenced from it live in
  `popcre/shared-db/docs/owner-rulings*.md`.
- Consumer-repo `shared-db/` folders are lagging mirrors. Never read those.
- Status model (library README): **Settled** (confirmed by Albert or a named
  authority), **Proposed** (awaiting approval), **Historical** (no longer
  controlling), **Unknown** (evidence does not answer). Status is set per page
  (`**Status:**` line under the title) and overridden per section
  (`**Status: Settled. Authority: … Effective: …**`, or `(Settled, <authority>,
  <date>)` in the heading). Many pages are Proposed as a whole with individual
  Settled sections; one section can also be *Retired* (treat as Historical).

POP business rules consumed by Oracle come from canonical shared-db documentation rather than Oracle code guesses.

Evidence: docs/business-rules-in-oracle.md

<!-- kb-decision {"id":"oracle.oracle-policy-source-of-truth-source-of-truth-verified-2026-12-13","kind":"incident","scope":"oracle-policy-source-of-truth","authority":"application","date":"2026-12-19","status":"settled","source":"docs/business-rules-in-oracle.md#source-of-truth-verified-2026-12-13","terms":["POP business rules source of truth","shared-db"],"bindings":["docs/business-rules-in-oracle.md"],"includes":["POP business rules consumed by Oracle come from canonical shared-db documentation rather than Oracle code guesses."],"excludes":["Excludes Oracle employee-facing operations and employee knowledge product."],"exception_to":[],"supersedes":[]} -->

## Implementation (2026-12-13)

Built as `apps/brain/brain/intake/business_rules.py` (job `business_rules_sync`, every 6 hours; setting `business_rules_sync_enabled`). Differences from the design below: the repository is public, so no token is used; sources are stored already read, tier `full` (not the operational `rag_only` tier), outside the map (`map_eligible = false`) with role `ideal_policy`, so extraction never sees them; each passage's `cmap.chunk.locator` holds the rule status, authority, effective date, commit and permalink; the answer context replaces the generic source tag with the rule tag, and `answer_local.md` says how to use each status. Retrieval never applies the routed-function scope to rules and always offers the closest four rule passages (`POLICY_CHUNKS`). `README.md`, `application-map.md` and `audit-inventory*` are skipped as navigation pages. Tests: `apps/brain/tests/test_business_rules.py`.

Oracle loads company policy records from the canonical shared-db library as implemented in docs/business-rules-in-oracle.md.

Evidence: docs/business-rules-in-oracle.md

<!-- kb-decision {"id":"oracle.oracle-policy-implementation-oracle-policy-library-loading","kind":"incident","scope":"oracle-policy-implementation","authority":"application","date":"2026-12-19","status":"settled","source":"docs/business-rules-in-oracle.md#implementation-2026-12-13","terms":["oracle policy loading","shared-db library"],"bindings":["docs/business-rules-in-oracle.md"],"includes":["Oracle loads company policy records from the canonical shared-db library as implemented in docs/business-rules-in-oracle.md."],"excludes":["Do not bypass canonical sources or modify unrelated scopes."],"exception_to":[],"supersedes":[]} -->

### POP's glossary page gives Oracle its words (2026-12-30)

`standard-terms.md` in the library is the only kept copy of POP's terms. Every library sync mirrors its tables into `cmap.business_term` as `canonical` rows marked `from_page` (`apps/brain/brain/standard_terms.py`). The page wins over a drafted or edited row of the same name; a term taken off the page is deprecated; a drafted row that is only another name for a page term is deprecated. To change a term, change the page: the map screen and its API refuse to.

- **Prompts:** `framing_block` (answers, recommendations, interviews) and the report prompt that writes questions list the approvals with their "Do not use" words, and any other term only when a phrase barred for it stands in the question or the report's data (the whole page would be about 1,500 tokens in each prompt). A word staff use is never replaced by another one, also when two mean the same (owner, 2026-12-30: "if staff use both then they're both ok").
- **After the model:** `say_in_pop_words` replaces the words the page bars for an approval in answers, new questions and disagreement summaries. Quotations (also unclosed), reported speech, block quotes, table rows, links, Chinese lines, sentences naming a status, names of documents and steps, and the sign-off of an e-mail stay. "Clearance" is left to the prompt, because customs clearance is correct.
- **Not rewritten:** a report question's `why` is its report's title and is matched by text, so it changes only when the report is written again.

Tests: `apps/brain/tests/test_standard_terms.py`.

### Policy and transaction evidence in answers
<!-- kb-decision {"id":"oracle.policy-and-transaction-evidence","kind":"contract","scope":"answer-source-evidence","authority":"application","date":"2026-12-13","status":"settled","source":"docs/business-rules-in-oracle.md#policy-and-transaction-evidence-in-answers","terms":["Delivery evidence and invoice limits","delivery","invoice","proof of delivery","receipt","partial shipment","citation","uncertainty"],"bindings":["apps/brain/brain/intake/business_rules.py","apps/brain/brain/item_trace.py","apps/brain/tests/test_item_trace.py"],"includes":["Oracle evaluates invoice, receipt and complete order-chain evidence separately","Policy passages state the expected process","An aligned invoice can support proof-of-delivery arrival on the billed order line"],"excludes":["A policy passage as proof of a transaction","An invoice alone as evidence of complete delivery or verified received quantity","A reversed or zero net shipment as proof of delivery"],"exception_to":[],"supersedes":[]} -->

Oracle presents the expected process from settled policy passages and
observed events from transaction evidence. Start a delivery question with
the company rule [OPS-3](https://github.com/popcre/shared-db/blob/main/docs/business-rules/company-operations-and-systems-of-record.md#ops-3-how-pop-learns-a-customer-received-goods).
The [item-trace tests](../apps/brain/tests/test_item_trace.py) exercise aligned
invoice evidence, separate order lines, receipt proof and unknown status.
The invoice-based fallback leaves billed quantity unset when the trace has
no verified billed quantity and keeps received quantity unverified.

## Design

Rules are **policy knowledge**, a separate kind from transactions (mail,
ClickUp, Teams, DesignFlow and ERP records). Oracle must never infer policy
from repeated transactions (plan C1), and must never present a Proposed rule
as how POP operates.

1. **Reader** (`apps/brain/brain/intake/business_rules.py`, new). Fetch the
   folder at the current `main` commit through the GitHub contents API with a
   read-only token for `popcre/shared-db` (stored in 1Password `vibe_coding`,
   Coolify env `BUSINESS_RULES_GITHUB_TOKEN`; Brain has no GitHub reader
   today). Record the commit SHA. Skip the run when the SHA is unchanged.
2. **Section parser.** Split each topic by Markdown heading. For every section
   keep: topic file, heading path, text, effective status (nearest section
   marker, else the page status; *Retired* maps to Historical), authority and
   effective date when stated, commit SHA and a permalink
   `https://github.com/popcre/shared-db/blob/<sha>/docs/business-rules/<file>#<anchor>`.
   A section with no recognizable status is stored as Unknown, never Settled.
   A settled section whose status line also names a proposed or unknown part stays
   Settled and carries those words as `open_part`; answers label it PARTLY SETTLED.
3. **Storage.** One `cmap.source` row per topic (origin `business_rules`,
   external_ref = file path, sha256 of text, so the existing dedupe and
   retraction in `intake/retract.py` apply) and its passages per section, each
   carrying `{kind: "policy", rule_status, authority, effective_date,
   commit_sha, permalink}` in metadata. No new table is required if passage
   metadata already holds JSON; otherwise add a nullable `policy` column in an
   Oracle (not shared-db) migration. A topic removed upstream retracts its
   source. The library is company-wide and contains no mail, so it is
   workspace-visible.
4. **Exclusion from transaction pipelines.** Policy passages bypass event,
   relation and flow extraction (`extract/decisions.py`, `extract/events.py`,
   `graph/project.py`): they are not observed events. They may link to journey
   stages and business objects by the library's own map (`application-map.md`
   task table) only.
5. **Answering.** Retrieval may return policy passages beside evidence. The
   answer labels them: "POP rule (Settled, <authority>, <date>)" or "Proposed
   rule, not yet approved". Settled rules state the expected process in C1
   priority reasoning ("expected process vs what deviated"); Proposed and
   Unknown rules may only be named as open questions. Historical sections are
   used only to explain old data. Citation opens the permalink, so a rule is
   checkable like any other source. Where a transaction contradicts a Settled
   rule, the answer reports the deviation; it never rewrites the rule.
6. **Freshness.** Show the commit date of the library read, like other
   sources' last-checked time.

Oracle separates policy rules from transaction evidence when composing operational answers.

Evidence: docs/business-rules-in-oracle.md

<!-- kb-decision {"id":"oracle.oracle-policy-design-oracle-policy-answer-design","kind":"incident","scope":"oracle-policy-design","authority":"application","date":"2026-12-19","status":"settled","source":"docs/business-rules-in-oracle.md#design","terms":["oracle policy design","transaction evidence"],"bindings":["docs/business-rules-in-oracle.md"],"includes":["Oracle separates policy rules from transaction evidence when composing operational answers."],"excludes":["Do not bypass canonical sources or modify unrelated scopes."],"exception_to":[],"supersedes":[]} -->

## Plan placement and work item

Placement: plan step **C1** ("Keep policies distinct from transactions"),
which starts after A2 and B1–B4. Implementing now would get ahead of plan
order, so this is the ready-to-execute item for the C1 lead. The reader and
parser (items 1–3) carry no answer-path risk and may be pulled earlier as an
independent release if the coordinator assigns a slot.

**C1-BR · lead-only.** Implement items 1–6 above. Done when:

- tests in `apps/brain/tests/test_business_rules.py`: page-Proposed page with a
  Settled section yields Settled for that section only; a Retired section is
  Historical; an unmarked section is Unknown; unchanged SHA skips; a deleted
  topic retracts; policy passages never produce events or flows;
- an answer test where a Proposed rule is asked about returns "Proposed, not
  approved" and never states it as practice;
- an answer test where a transaction contradicts a Settled rule reports the
  deviation and cites both;
- live proof: production source count for origin `business_rules` equals the
  topic count at the recorded SHA, and one live answer cites a Settled rule by
  permalink.
