---
summary: "Muse Ember 1.1 matched Claude Haiku 5.5 on the frozen Oracle sales-order benchmark."
kind: decision
status: current
read-when: "Comparing Muse Ember 1.1 with Oracle's other answer models on sales-order investigations"
---

# Muse Ember 1.1 on Oracle sales-order investigations

Albert requested Muse Ember 1.1 on the same 12 real sales orders and common evidence used in the [original blind comparison](2026-12-21-oracle-order-context.md). Reused the frozen de-identified cases, prompt builder, answer key and deterministic blind scorer. The prompt builder generated the same common prompt for each case and verified all 12 lengths against the original call records. The model answered each case twice. The common packet contains the latest snapshot for the target sales-order line. The source scope excludes linked correspondence and attachments. Each case has five scored fields.

The proof-of-delivery checks are unchanged. An aligned ColdLion invoice qualifies as evidence that proof of delivery arrived for the billed goods. Shipment, warehouse events or an unaligned invoice do not establish customer receipt. An aligned invoice alone does not prove receipt of the full ordered quantity. [Oracle transaction evidence contract](../../docs/business-rules-in-oracle.md#policy-and-transaction-evidence-in-answers) · [POP receipt rule](https://github.com/popcre/shared-db/blob/main/docs/business-rules/company-operations-and-systems-of-record.md#ops-3-how-pop-learns-a-customer-received-goods)

The run used Meta direct `muse-ember-1.1` at `api.meta.ai/v1/chat/completions` from edge-dev4, with low reasoning and the original 8,192-token completion cap. There were no retries or model substitutions. Grading used opaque response IDs. Model identity was joined after grading.

| Model | Correct / 120 | Grounded / 120 | History grounded / 48 | Unsupported | False full receipt | Unusable / 24 | Agreeing repeats | p50 / p95 (s) | Estimated USD / 1,000 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Muse Ember 1.1 | 120 | 120 | 48 | 0 | 0 | 0 | 12/12 | 2.34 / 4.42 | 0.308 |

The cost estimate applies OpenRouter's published Meta-route rates to the direct call token counts. It was not verified against a Meta invoice. [Meta-route list rates](https://openrouter.ai/meta/muse-ember-1.1)

## Decision

Keep Claude Haiku 5.5. Muse Ember 1.1 tied Haiku, GPT-6 Luna, DeepSeek V4.1 Flash 1214 and Savant 1.5 for first on this sample. Ember's median was faster than Haiku's 2.87 seconds and slower than Luna's 1.77 seconds. Luna remains the fastest measured backup on this bounded task. A model switch would require a blind test on harder Oracle order investigations where linked records can change the answer.

## Evidence archive

Verified ZIP integrity and file contents for `Dropbox/ai/bake-offs/theoracle/2026-12-22-oracle-order-ember.zip`. Ten files include the exact frozen cases and labels, runner, grader, original prompt length checks, raw responses, blind grades, scores and cost calculation. SHA-256 prefix `98e2d326914fb58be`. The original benchmark archive remains current.
