---
summary: "Fresh searches and final checked answers for 20 business questions with and without matched names and descriptions."
kind: proof
status: current
read-when: judging Oracle name matching and description spending against answer quality
---

# Do matched names improve the final answer?

Albert requested a fresh comparison starting before document selection. This extends the [draft-only replay](2026-12-28-map-value.md) for [#768](https://github.com/u2giants/theoracle/issues/768) and [#1920](https://github.com/u2giants/theoracle/issues/1920).

## Design

Oracle revision 0027eca0, two isolated local variants, read-only current Oracle data, no changes to live service settings. Both ran the normal local evaluation path through final sentence verification. Fresh searches on every pass. No saved prompts, documents, or answers supplied to the writer. The original 20 questions and their reference points came from the [December 25 set](2026-12-25-answer-effort.md). Two runs each, without history. Source data could change between calls.

- Full used the real company graph, matched entities, descriptions, linked search and reports.
- Off returned no entities, graph nodes, links or function/company reports from the start. That leaves original names in the documents, direct text and vector searches, quoted passages, business rules, process steps and department routing available to both. No database rebuild. This measures the added value of this whole group of features at question time. It cannot isolate the historical benefit of each background job or measure alerts and standalone reports.

Both used the same Oracle settings for this test, including 12,000 context tokens and passage signature search. Local stage selection used voyageai/voyage-4-lite for embeddings, anthropic/claude-haiku-5.5 for writing and meta-model-api/muse-ember-1.1 for support, with Oracle's normal provider routing. No forced host or reasoning override. The local evaluation does not duplicate production network latency.

## Scoring

The same blind grader as before (claude-haiku-5-5 via Anthropic Messages, default effort) scored four shuffled final answers at a time against the cited-point rubric. A point needs a citation marker. Oracle separately checked sentences against their evidence. This is coverage against a reference, not independent human certification of accuracy. One margin question tests declining separately. The other 19 have 58 points per pass. The retired licensing restriction was corrected in both arms per shared-db product-development-workflow.md, Licensing status — backwards moves. We also check sensitivity to omitting the broad licensor approval question (OPS-7 specifically addresses packaging) and the manufacturing question (the key says two countries only but also names a US manufacturer).

## Findings

| Variant | Cited points by run | Overall | All points covered | Conflicts with key | Search timeouts | Median / p95 seconds |
| --- | --- | --- | --- | --- | --- | --- |
| Full | 35 + 38 | 73/116 (62.9%) | 12/38 | 4 | 18/40 | 63.9 / 103.6 |
| Off | 31 + 34 | 65/116 (56.0%) | 10/38 | 3 | 2/40 | 44.7 / 84.0 |

All four margin responses declined. Every factual pair was included. One full response reached the time limit without a verified answer and scored zero. Runs interrupted by the external runner were resumed for missing results. Some attempts overlapped. One saved final result per question, variant and run was scored. The two runs changed point counts on 4 of 19 questions with matching and 8 without.

The sources kept for writing changed in 26 of 38 factual pairs. All 40 full searches returned matched entries. All 40 off searches returned zero entries and zero reports. Full covered more points in 13 pairs, tied in 21 and lost in 4. Both passes favored full on the packaging procedure, the three approval stages, linesheets and customer classification. Both favored off on missing testing reports. The earlier draft result for that question reversed.

- With neither search reporting a timeout, full covered 38/59 points versus 34/59. Removing the two ambiguous questions gave 71/106 versus 63/106 across all searches.
- A second blind grading with the order shuffled gave 72/116 versus 62/116 and one conflict each. Conflicts are too unstable to claim a reduction in errors.
- Resampling the 19 questions as pairs with both runs together (10,000 draws, seed 1228) gave a 95% interval of −0.9 to +14.3 percentage points around the primary +6.9 point difference. This small set cannot establish the company-wide gain.

## Spending decision

Keep the existing map available. These results do not justify expanding blanket background processing for staff answers alone. Prioritize frequently used records and test targeted updates before changing the service. No production change or model switch.

Oracle estimated $13.50 on December 27 and $29.51 on December 28 through 3:36 PM EST for linking and descriptions ($43.01 total, 47 unpriced calls). This includes backlog and is not a daily forecast. The test consumed about 2.14 million recorded answer, support and embedding tokens with matching versus 2.19 million without. Combined token counts do not separate input and output charges, so dollars per 1,000 answers cannot be reliably inferred. At the observed two extra complete responses per 38 factual attempts, 100 comparable attempts would produce about five additional complete responses. At $29.51 of background work per 100 attempts each would need to save about $5.61 to break even. This is a scenario, not measured usage or savings.

## Evidence archive

Dropbox/ai/bake-offs/oracle/2026-12-28-fresh-search.zip, 127 files, verified SHA-256 prefix 7611eeac2d5e14f0. Includes final answers, source selections, counters, reference questions, both grading passes and analysis scripts.
