---
summary: "Meta spending tests for direct lookups, queue priority and repeated descriptions. No proven background savings."
kind: proof
status: current
read-when: assessing selective matching or avoiding duplicate description work
---

# Which Oracle work can we safely skip?

Albert requested tests of three proposed changes. [#768](https://github.com/u2giants/theoracle/issues/768) and [#1920](https://github.com/u2giants/theoracle/issues/1920). Read-only comparison at a270b70e. No rollout. On December 28 around 9:14 PM EST the production estimate for Meta was $55.23 including $38.80 for matching and descriptions (102,071 calls, 39 unpriced in that category). Offline test costs are separate.

## Direct lookup

The [20-question experiment](2026-12-28-fresh-search.md) produced only two factual questions with full coverage twice in both variants. We selected these as the strongest candidates. Nine ties included seven with incomplete coverage. This is a favorable sample and cannot validate a general routing rule.

Fresh local searches twice per variant for customer receipt and Licensing Sheet Automation. Same settings as the earlier test. Full had normal graph access. Direct suppressed entity lookup, linked search and reports before retrieval. Both kept final sentence verification. Models were voyageai/voyage-4-lite via OpenRouter, anthropic/claude-haiku-5.5 via Anthropic and meta-model-api/muse-ember-1.1 via Meta. Default reasoning, no host pin. Oracle priced each returned Meta reply using its usage and cost calculator. No missing Meta prices. Two shuffled blind gradings with claude-haiku-5-5 via Anthropic Messages used the stored reference points and cited-point rubric. Grader differences apply equally to both variants.

| Variant | Cited points by grading | Contradictions | Errors | Median / p95 seconds | Meta calls | Meta USD | USD per 1,000 answers |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Full | 12/12 and 10/12 | 0 | 0 | 73 / 86 | 104 | 0.028757 | 7.19 |
| Direct | 12/12 and 10/12 | 0 | 0 | 46 / 73 | 99 | 0.027771 | 6.94 |

Scores tied on every pair. The $0.000986 difference across four answers (3.4%) was smaller than the variation between runs. Direct cost more in one Licensing Sheet Automation run. The equivalent $0.25 per thousand applies only at this question mix. Skipping lookup does not stop background work. No evidence of general equivalence or reduction in unsafe answers.

## Priority replay

Preserved the 867 withdrawal, replacement or report-priority entries at the front of the live 19,992-entry snapshot. Compared the next positions at a 1,970-entry total, the last completed run's description count. Ranked other entries by question frequency, then source count and mentions. For each of the 20 questions we withheld that question from the first pass used for ranking and measured overlap with matched entries from its second pass. All work remains in both queues.

Current order reached zero of 20 overlapping record appearances. Ranking by source count and mentions alone reached four. Question frequency plus those counts reached nine across five questions. Including the same questions in ranking reached all 20, an optimistic repeat test. This measures earlier availability only. No extra correct answers or eliminated calls established. No dollar credit for delay.

## Repeated descriptions

Of 19,125 ordinary entries, 16,520 needed a first description and 2,605 were refresh candidates. Replayed the quote selection on shared, eligible, current sources. Reconstructed the previous input from the prior mention count ordered by source creation, then mention ID, compared with the current set. Used the first 100, distinct quotes, sorted names and first 12 quotes. Production takes an unordered sample and does not preserve the old prompt. This is a simulation. Excluded 1,046 records with incomplete counts or over the sample limit.

Of 1,559 comparable refreshes, 28 reconstructed inputs matched. Only nine also had identical reconstructed source sets. None of those nine had stored source history to confirm the earlier input. The archived replay uses hashes of inputs rather than raw messages. Never infer unchanged sources from identical text alone. No rewrite was safely removable on this evidence.

## Decision

Retain current behavior. No model change or backup selection. No verified background savings. Require actual identical input and source history, including withdrawal checks, before skipping a rewrite. Test a broader independent set before changing answer routing.

## Evidence archive

Dropbox/ai/bake-offs/oracle/2026-12-28-meta-savings.zip, 64 files, verified SHA-256 prefix c18af441952b525f. Includes snapshots, replay scripts, source comparisons, fresh responses, cost records and blind scores.
