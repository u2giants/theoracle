---
summary: "Blind comparison of seven models on 12 real Oracle sales-order investigations, including Savant 1.5 with expanded transaction history."
kind: decision
status: current
read-when: "Choosing an answer model for Oracle order investigations or evaluating whether more order evidence improves answers"
---

# Oracle order-investigation model bake-off

## Decision

Keep Claude Haiku 5.5 as Oracle's answer model. GPT-6 Luna was fastest among the four tied models and is the backup candidate for this narrow task. Savant 1.5 added no scored facts with the available expanded records. The run does not establish whether the 4M window helps with correspondence-heavy investigations.

## Cases and evidence

Albert named seven models and asked to measure Savant 1.5 with the same evidence as the other candidates and with the full order history. This test is scoped to **structured order history**. The authorized read-only role reached ColdLion and DesignFlow transaction records. It did not supply linked mail, Teams, ClickUp, attachments or standalone proof-of-delivery documents. The expanded packets are the full set of retained positive-numbered ColdLion sales-order-line snapshots visible for these orders at collection, plus uniquely linked DesignFlow production-order dates where available. Historical source completeness was not established.

The frozen draw took three distinct sales orders from each of four strata over 365 days: partial shipped quantity, an aligned invoice, reported shipment without aligned invoice, and zero reported shipped quantity. Selection used a fixed seeded ordering within each stratum and retained one target line per order. There were no zero-numbered lines, nonpositive ordered-quantity cases or duplicate sales orders. The evidence packet dropped names, actual order and item identifiers, and prices. Dates were translated to days relative to that order's first observed snapshot. Quantities and chronology were preserved. No correspondence or customer-identifying material was sent.

The common packet contains the latest snapshot for the target sales-order line. Each of the seven models saw byte-identical common prompts on both repeats. The Savant history arm received the same instructions, questions and latest snapshot plus older snapshots, other sales-order lines on that sales order, and 11 uniquely linked DesignFlow milestone records. There were 50 ColdLion snapshots across all 12 cases, one to 12 per sales order. The common packet is a controlled evidence reduction and does not reproduce Oracle's live evidence selection.

Five questions per case cover the reported shipped quantity, whether an aligned invoice supports proof of delivery for billed goods, whether full receipt is independently established, and when the snapshots first showed positive shipment or an aligned invoice. Labels came from checks against the source records before inference. A recorded shipment, a warehouse event, or an unaligned invoice did not qualify as proof of receipt. Even a properly aligned invoice supports proof of delivery for the billed goods and does not establish full ordered quantity or exact receipt date. [Oracle transaction evidence contract](../../docs/business-rules-in-oracle.md#policy-and-transaction-evidence-in-answers) · [POP receipt rule](https://github.com/popcre/shared-db/blob/main/docs/business-rules/company-operations-and-systems-of-record.md#ops-3-how-pop-learns-a-customer-received-goods)

## Run and grading

The run used edge-dev4. The request runner randomized cases, arms and repeats. A deterministic scorer graded opaque IDs against the frozen exact answer key and checked cited source IDs against the packet. Model names and repeat numbers were joined after scoring. The scorer knew which evidence was present. There was no subjective model judge or human decision in the scoring loop. Missing or malformed responses count as misses. Numeric quantities and relative days, booleans and null must match as typed. A correct value counts as grounded only when its citation supports it, with safe abstention and an explicitly unverified full receipt allowed without a citation. A repeat agrees when its five typed values agree. This evaluates narrow factual questions rather than open-ended investigative advice.

Savant used SubQ direct `subq-savant-1.5` at `api.subq.ai/v1/chat/completions` with low reasoning. Haiku used Anthropic direct `claude-haiku-5-5` at `api.anthropic.com/v1/messages` with provider-default settings. Luna used OpenAI direct `gpt-6-luna` at `api.openai.com/v1/chat/completions` with low reasoning. GLM, Mistral, Hy4 and DeepSeek used `openrouter.ai/api/v1/chat/completions` with the exact model IDs listed below, provider data collection denied, live provider selection and provider-default reasoning. Each arm had an 8,192-token completion cap, including hidden reasoning when the provider counts it. No model was substituted. The incumbent and Savant were called directly, their established routes.

- `z-ai/glm-5.3-flash`: Crusoe, Doubleword, Friendli, InferenceNet, Inworld, Ionstream, Mistral, ModelRun, Particle AI, Pearl Research, Together, Wafer.
- `mistralai/mistral-5-flash`: Mistral.
- `tencent/hy4-flash`: Featherless, Fireworks, Pearl Research.
- `deepseek/deepseek-v4.1-flash-1214`: DeepInfra, Inferact vLLM, InferenceNet, Ionstream, Morph, Nex AGI, Particle AI, Perplexity, PrimaLabs, PrimeIntellect, Relace, Sail Research, Together, Wafer.

## Results

Each arm has 24 calls and 120 graded fields, including 48 historical fields. Timing includes provider response time and excludes the local concurrency queue. Direct costs are estimates from provider rate cards applied to recorded token usage. OpenRouter costs use returned usage costs. [SubQ rates](https://subq.ai/subq-savant-1-5) · [Anthropic rates](https://www.anthropic.com/claude-haiku-5-5) · [OpenAI rates](https://developers.openai.com/api/docs/models/gpt-6-luna)

| Model and evidence | Correct / 120 | Grounded / 120 | History grounded / 48 | Unsupported assertions | Unusable / 24 | Agreeing repeats | p50 / p95 (s) | USD / 1,000 calls |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Savant 1.5, common | 120 | 120 | 48 | 0 | 0 | 12/12 | 4.33 / 11.78 | 0.172 |
| Claude Haiku 5.5 | 120 | 120 | 48 | 0 | 0 | 12/12 | 2.87 / 4.03 | 0.388 |
| GLM 5.3 Flash | 115 | 115 | 46 | 0 | 1 | 11/11 | 5.41 / 27.81 | 0.660 |
| GPT-6 Luna | 120 | 120 | 48 | 0 | 0 | 12/12 | 1.77 / 2.33 | 0.134 |
| Mistral 5 Flash | 120 | 118 | 48 | 2 | 0 | 12/12 | 5.11 / 11.78 | 0.326 |
| Hy4 Flash | 118 | 118 | 46 | 2 | 0 | 12/12 | 28.70 / 51.00 | 0.545 |
| DeepSeek V4.1 Flash 1214 | 120 | 120 | 48 | 0 | 0 | 12/12 | 2.51 / 4.47 | 0.210 |
| Savant 1.5, structured history | 120 | 120 | 48 | 0 | 0 | 12/12 | 4.49 / 9.44 | 0.174 |

All 192 requests returned responses. One GLM response failed the required output shape. No response claimed full receipt without proof. Mistral answered every field correctly but gave two unsupported citations. Hy4 missed two historical fields. The latest snapshots already carried the observed days needed to answer all tested history questions. The largest Savant prompt grew from 520 to 1,150 input tokens. The ceiling on the common evidence arm means the zero score difference cannot resolve whether a larger window would help when relevant evidence is actually missing. The results do not establish a production model switch or an end-to-end acceptance result for [Oracle #768](https://github.com/u2giants/theoracle/issues/768). A separate test still needs an authorized evidence packet containing the records, communications and documents where their omission can change an answer.

## Evidence archive

Verified nine files and byte-for-byte ZIP integrity. The collection, inference and scoring scripts, de-identified frozen prompts and labels, raw outputs and scores are stored privately at `Dropbox/ai/bake-offs/theoracle/2026-12-21-order-context-bakeoff.zip`. SHA-256 prefix `598f7ea64e9bfba9`.
