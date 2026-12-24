---
summary: "Linked mail and pick summaries resolved 12 unknowns across four sales orders twice. Keep Haiku 5.5."
kind: proof
status: current
read-when: Evaluating linked order evidence and citation accuracy for Oracle issue 768
---

# Linked sales-order comparison, December 22, 2026 EST

Keep Claude Haiku 5.5. Albert requested the [follow-up](https://github.com/u2giants/theoracle/issues/768#issuecomment-7976340279) to the [original comparison](2026-12-21-oracle-order-context.md) including [Ember](2026-12-22-oracle-order-ember.md). Five matched arms plus the Luna recovery scored every field. None beat Haiku. No production changes or new backup selection.

## What changed the answer

Savant's matched answers correctly left 12 facts unknown. In both repeats its expanded answers supplied all 12 with the right sources. Each of eight carton answers cited the pick summary, each container count cited the packing email and each scheduled delivery day cited the buyer reply. One order occupied two containers. Pick quantities stayed correct. No usable answer inferred actual receipt. The expanded run lost four fields on one malformed control response.

The common packet contained a pick register extract with another order as a distractor and the seller's request to confirm delivery. Expansion added the corresponding summary totals, allocations and reply. The buyer settled a scheduling question for the shipping team. A request alone leaves it open. The schedule cannot establish receipt under [Oracle policy](../../docs/business-rules-in-oracle.md#policy-and-transaction-evidence-in-answers) and [OPS-3](https://github.com/popcre/shared-db/blob/main/docs/business-rules/company-operations-and-systems-of-record.md#ops-3-how-pop-learns-a-customer-received-goods).

All four orders from one authorized Outlook forward shared one appointment. They represent one scheduling decision. The acceptance inventory and previous structured archive alone lacked this linked packet. No sealed pilot material or fresh production database reads were used. The private references identify four messages and six PDFs. The key used distinct ticket headers across 11 pages, checked customer PO numbers against sales orders and ticket numbers, excluded other orders and repeated pages, and reconciled all six tickets with the register, four summaries and five allocations. The original request and buyer response share a conversation and identify all four orders. The key was source-derived before inference without candidate answers or a second human reviewer.

Identical archived controls used the first full shipment with aligned invoice, partial shipment and shipment without aligned proof from the original draw. These test billed-goods proof, arithmetic and unknown receipt. The prior historical questions were replaced to measure evidence dependence. Only de-identified extracts were sent. Matching held each prompt fixed across candidates. Expansion changed only the evidence. This small purposive test measures evidence availability. It establishes neither a large-window benefit nor performance on unseen order families. Adoption would require broader independent comparisons with expanded evidence for challengers and incumbent and separate authorization.

## Blind scores

Two calls per case per arm, 14 calls and 64 fields each. Frozen manifest SHA-256 prefix 85e21192f0f76dd6. Random IDs were graded against packet-specific answers and permitted source IDs before joining identities. Unknowns require null and no citation. Grounded requires both checks. Citations show supported over supplied, with omitted fields counted as misses in grounded. Stable counts identical valid pairs including citations out of seven. No unsupported received quantity was asserted.

| Arm | Values | Grounded | Citations | Unusable calls | Stable | Seconds p50 / p95 | Input tokens total / max | USD per 1,000 calls |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Haiku |64|64|24/24|0|7|2.22 / 3.80|5102 / 367|0.2602|
| Savant matched |64|64|24/24|0|7|3.91 / 7.30|4424 / 318|0.0977|
| Ember |64|64|24/24|0|7|1.77 / 3.05|3074 / 224|0.2215|
| DeepSeek |64|64|24/24|0|7|2.38 / 8.28|3444 / 248|0.1087|
| Hy4 |64|64|24/24|0|7|6.43 / 12.34|3328 / 242|0.1136|
| Mistral |64|61|21/24|0|6|2.67 / 4.58|3160 / 228|0.1545|
| GLM |60|58|22/24|1|6|5.73 / 68.84|3148 / 229|1.0266|
| Luna direct |0|0|0/0|14|0|0.14 / 0.28|unreported|unknown|
| Luna fallback |64|64|24/24|0|7|6.09 / 11.81|3158 / 229|0.0553|
| Savant expanded |60|60|45/45|1|6|4.70 / 9.84|4884 / 377|0.1404|

Mistral used nested IDs instead of the requested top-level source. GLM cited unknowns and hit one completion limit. All 14 OpenAI requests returned credit exhaustion. A separately masked Straitly replay used identical prompts and scoring after the initial grades. Its route was known as the sole recovery candidate. All 140 attempts remain archived. Timings exclude queueing, with nearest-rank p95.

Direct routes used Anthropic messages claude-haiku-5-5 (default), SubQ subq-savant-1.5, Meta muse-ember-1.1 and OpenAI gpt-6-luna (low), then Straitly openai/gpt-6-luna (low). Other calls used OpenRouter with data collection denied and default reasoning for z-ai/glm-5.3-flash, mistralai/mistral-5-flash, tencent/hy4-flash and deepseek/deepseek-v4.1-flash-1214. Chat completions except Anthropic, 8192 completion tokens, no host pins. Exact endpoints and responding hosts are in the archive. Costs use returned gateway usage, prior direct rates and an Ember blended per-token estimate from the prior run. These are estimates.

## Evidence archive

Dropbox/ai/bake-offs/theoracle/2026-12-22-linked-orders-768.zip contains 33 files, including source documents, references, frozen prompts and key, runners, raw replies, blind grades, joins and paired changes. Integrity and byte equality verified. SHA-256 prefix fa20fc60bcd934d2. The original control archive remains required for rebuilding the draw. The prior handoff is retained as historical evidence because its status line lacks the required committed-and-pushed declaration.
