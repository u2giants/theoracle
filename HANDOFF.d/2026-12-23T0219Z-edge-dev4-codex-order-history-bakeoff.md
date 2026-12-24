---
issue: 768
status: BLOCKED
owner: codex/oracle-order-history-handoff
---

# Oracle order-history bake-off handoff

## 0. Business decisions only the owner can make

None. Albert already requested the real-order comparison, including the Savant 1.5 common and expanded evidence runs, and later requested Muse Ember 1.1 on the same common evidence. Keep Claude Haiku 5.5 under the recorded decision. The remaining block is access to authorized evidence.

## 1. What this application is

[The Oracle](https://github.com/u2giants/theoracle) answers POP staff questions with citations. Its web app runs on Vercel and its Python Brain runs on Coolify. It reads order evidence from ColdLion, DesignFlow and other governed sources. See [service inventory](https://github.com/u2giants/theoracle/blob/main/docs/agents/09-container-and-service-inventory.md).

## 2. Goal

Find whether a different answer model or broader evidence improves real sales-order investigations. Compare identical evidence first, then isolate Savant 1.5's result with expanded evidence. The question is whether omitted records change the answer.

## 3. Verified state

- [The context audit](https://github.com/u2giants/theoracle/issues/768) remains open for the harder proof. The original structured-history comparison is recorded in [the December 21 bake-off](https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/2026-12-21-oracle-order-context.md) and the repeat in [the December 22 Muse Ember record](https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/2026-12-22-oracle-order-ember.md). Both are merged and indexed. The records identify the verified private Dropbox archives.
- The original comparison ran 192 calls on 12 de-identified real sales orders. Savant, Haiku, Luna and DeepSeek grounded 120/120 fields on common evidence. Ember also grounded 120/120 in 24 matched calls, with 2.34 seconds median versus Haiku's 2.87 and Luna's 1.77. Keep Haiku. No model setting was changed.
- Savant grounded 120/120 with the expanded structured packet. Its largest input was 1,150 tokens. The larger test with decisive correspondence or attachments has zero scored cases. The order-record collection was read-only. No migration, publication of source evidence, or shared database ownership change was part of the benchmark.
- Live Oracle production settings confirmed Haiku 5.5. The standing read route was merged in [ai-devops #3850](https://github.com/popcre/ai-devops/pull/3850) and verified from the installed Windows toolkit on edge-dev4. Production write authorization was preserved.

## 4. Attempts and limitations

- The Oracle directory reader could see ColdLion sales-order snapshots and matched DesignFlow dates. It did not expose linked correspondence, attachments or standalone proof-of-delivery documents. The expanded packet therefore tested retained structured records only.
- The selected historical questions reached a ceiling. The latest snapshots already contained the observed dates needed to answer the questions. Repeating the same narrow draw does not establish a benefit from four million tokens.
- For the original run OpenRouter blocked the Savant, Haiku and Luna routes on the tested credential. Their established direct routes answered successfully. Muse Ember 1.1 used Meta direct. Provider routes and result comparability are documented in the two records.

## 5. Evidence that governs the next test

Use [Oracle's evidence refactor STATUS](https://github.com/u2giants/theoracle/blob/main/plan_oracle_evidence_refactor.md#status) and [Oracle's policy and transaction evidence contract](https://github.com/u2giants/theoracle/blob/main/docs/business-rules-in-oracle.md#policy-and-transaction-evidence-in-answers). Under [OPS-3](https://github.com/popcre/shared-db/blob/main/docs/business-rules/company-operations-and-systems-of-record.md#ops-3-how-pop-learns-a-customer-received-goods), an aligned ColdLion invoice establishes proof of delivery arrived for the billed goods by the invoice date. Shipment, warehouse receiving and partial invoice coverage do not establish full customer receipt, an exact receipt date, or a received quantity.

## 6. Exact next steps

1. Read issue 768 and the STATUS. Check whether an authorized order-specific evidence packet from the existing acceptance workflow contains linked emails and attachments. Success means access and provenance are verified per source and a planned case can be reconstructed without widening access. If those sources remain unavailable, preserve the live-proof item on 768.
2. Freeze de-identified cases, original independent source references and expected answers before inference. Include cases where a withheld communication or document changes an answer, plus completed, partial and missing-proof controls. Success means an exclusion check rejects unrelated order lines and an inclusion check reproduces the changed answer from the actual source.
3. Run the same prompt twice per candidate on matched evidence. Run Savant on the expanded packet under the same settings. Preserve random IDs, score independently against the frozen answers, then join model identities. Record input tokens, correctness, citation support, errors, latency and cost. Success means every arm has a planned or failed-response denominator and the evidence difference can explain any change in score.
4. Update the existing bake-off register and issue only after checking the private archive and actual results. Success means the matched and expanded results, any genuine context effect, and unresolved permissions are reproducible from the signed delivery record.

## 7. Constraints

Use approved Oracle sources and routes. Preserve the distinction between a model change and an evidence change. Keep row-level inputs, answers and labels private. Do not reopen the formal acceptance plan or substitute this smaller comparison for its sealed pilot. Keep the currently configured answer model unless a stronger blind test and authorized change warrant a switch.

## 8. Access and environment

The first two runs used edge-dev4. Retrieve only approved credentials through 1Password `vibe_coding`. Store private evidence in the Dropbox location cited by the bake-off records. Use the already documented read-only routes and a private evidence export bounded to the selected sales orders. A credential used for a route does not grant any new permission on other sources.

## 9. Open proof

- [ ] live proof — linked emails and attachments for the selected sales orders, followed by a scored matched-versus-expanded replay. Owner of record is the Oracle workstream under [#768](https://github.com/u2giants/theoracle/issues/768). The previous test answered a narrower question and did not test a case that needs a four-million-token window.
