---
summary: Decision sources and workflow boundaries for this project.
kind: living
status: current
read-when: Starting work or recovering a decision
---

# Engineering decisions

Check the linked section and its exceptions before applying a decision.

- [consolidate d13 ultra retire scaledown](../docs/decisions/2026-12-01-consolidate-d13-ultra-retire-scaledown.md#decision--consolidate-decisions-on-liquidd13-ultra-route-openai-direct-and-retire-scaledownai) — 2026-12-01 owner ruling: route openai/* via direct OpenAI key (PR #772), consolidate triage on OpenRouter liquid/d1.3-ultra (PR #774), and retire scaledown.ai.
- [oracle advice and exceptions](../docs/decisions/2026-12-12-oracle-advice-and-exceptions.md#test-which-problem-oracle-recommends-fixing-first) — Oracle acceptance scores the first recommended action and tests exceptions separately in each business group.
- [Delivery evidence and invoice limits](../docs/business-rules-in-oracle.md#policy-and-transaction-evidence-in-answers) — Oracle evaluates invoice, receipt and complete order-chain evidence separately
- [Colab GPU offload](../docs/architecture.md#google-colab-gpu-batch-offload-664) — GPU-heavy batch offload runs through the documented Colab pipeline described in docs/architecture.md.
- [oracle components](../docs/architecture.md#components) — Oracle separates its core services and API boundaries according to docs/architecture.md.
- [Oracle identity model](../docs/architecture.md#identity-model) — Oracle enforces the identity model documented in docs/architecture.md across Brain and service paths.
- [project manager message intake](../docs/architecture.md#project-manager-message-intake-607) — Project-manager message intake follows the architecture contract documented in docs/architecture.md.
- [oracle policy design](../docs/business-rules-in-oracle.md#design) — Oracle separates policy rules from transaction evidence when composing operational answers.
- [oracle policy loading](../docs/business-rules-in-oracle.md#implementation-2026-12-13) — Oracle loads company policy records from the canonical shared-db library as implemented in docs/business-rules-in-oracle.md.
- [POP business rules source of truth](../docs/business-rules-in-oracle.md#source-of-truth-verified-2026-12-13) — POP business rules consumed by Oracle come from canonical shared-db documentation rather than Oracle code guesses.
- [teams command wrapper](../docs/architecture.md#teams-native-command-wrapper) — Teams interactions route through the Teams-native command wrapper documented in docs/architecture.md.
- [Teams live meetings](../docs/architecture.md#teams-live-meetings-recallai) — Teams live meeting recording uses the Recall.ai integration authorized for Oracle.
