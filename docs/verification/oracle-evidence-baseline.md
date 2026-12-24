---
summary: "A1 counts-only baseline for the Oracle evidence refactor (#768): release identity, model routes, corpus funnel and failure inventory."
kind: proof
status: done
read-when: "Starting B1-B4 or comparing a later run against the A1 baseline."
---

# Oracle evidence baseline (A1)

Measured 2026-12-13 12:00–12:40 AM EST, read-only. Counts only; raw IDs and product codes live in the private A1 manifest (sha256 `382e4d82…06a8`).

## Release identity
- Brain `oracle-brain` on Coolify: deployed commit `79d7f2ea`, finished 2026-12-12 10:25 PM EST, running:healthy, worker not draining.
- Web on Vercel: deployment `dpl_Hyv1pYTGNw6jYWRXtcYiy2NV1zvF`.
- Graph version 39. Last stored evaluation 2026-11-12 (score 0.4892, 15 questions, not accepted). The December 8- and 6-question sets have **no stored runs**: recorded missing.

## Model routes
Seats: answer = claude-haiku-5.5; flat/global answer/converse = muse-ember-1.1; grading, reports, resolve, recommend, process, contradictions, vision = gpt-6-luna; embed = voyage-4-lite.
Actual extraction rows, last 7 days: liquid/d1.3-ultra 197,445; glm-5.3-flash 45,485; muse-ember-1.1 29,565; gpt-6-luna 37,803; subq-savant-1.4 951; deterministic 4,152; **no model recorded 9,448**.

## Email funnel (production now)
| Boundary | Count |
|---|---|
| Collected email items | 55,719 |
| Dropped at item level (notification 1,251 · duplicate 183 · empty 134 · secret 92 · marketing 86 · reaction 4) | 1,750 |
| Threads kept / dropped / pending | 29,841 / 7,951 / 9,674 |
| Live email sources (library) | 27,356 |
| Live email chunks (searchable) | 182,601 |
| Kept threads with no source yet | 18,391 |

Processing lag: newest item collected 11:00 PM EST Dec 12 (≈1 h); oldest pending email thread since 12:15 AM EST Dec 2 (≈11 days).

## Order evidence (shared database, last 365 days)
1,979 order lines; 1,763 carry a production reference; 1,587 match a production order; **4** have a ship or warehouse date; 1,302 picked; 879 invoiced with proven dates. No customer-receipt table exists (only sample shipments). Oracle holds 802 order-history sources.

## Failure inventory
1. **Mail visibility (B1) — confirmed failure:** all 26,842 live email sources are workspace-visible as raw mail by code default (0 restricted, 0 quarantined). Owner ruling 2026-12-13: employees never see mailboxes or individual emails, only Brain answers with non-raw evidence references. Recorded in owner-rulings by B1.
2. **Unrouted extraction (D1):** most extraction runs on models holding no seat; 9,448 rows have no model recorded.
3. **Backlog (C3):** 9,674 pending email threads up to 11 days old; 18,391 kept threads never reached the library.
4. **Receipt evidence (B4):** no authoritative customer-receipt feed; shipping dates on 4 of 1,587 linked lines.
5. **Order coverage (B4):** 802 Oracle order sources vs 1,979 source lines.
6. **Benchmark (A2/E1):** December question sets unrecoverable from stored runs.

## Rehearsal set
Five products (≥3 orders, ≥2 customers, seeded draw; one with four production orders) and a 138-item stratified email replay are frozen privately. Products are drawn from structured order/production records only; mail is excluded until the visibility policy exists. 

## Source-side check (Microsoft Graph, read-only, inside oracle-brain adb6d95e, 2026-12-13 2:30 AM EST)
The frozen replay was reproduced exactly (138 items, digest matches). Its 131 conversations were looked up directly in 300 roster mailboxes, with 0 lookup failures.

| Count | Value |
|---|---|
| Conversations found at source | 102 of 131 |
| Source copies → unique messages | 2,264 → 1,245 |
| Oracle active unique messages | 563 (+68 retracted only) |
| Matched | 505 |
| At source, missing from Oracle | **673 (54%)** |
| In Oracle, not at source (fully searched conversations) | 12 |

7. **Message loss (B1/C3):** more than half of the source messages in sampled conversations never reached Oracle. Part may predate the collection window; separating window limits from true loss belongs to C3. 23 sampled items had no roster mailbox.

## Reference trial
Independent auditor session assigned (recorded privately). The auditor caught both blind canaries, including the planted swapped order link. The coordinator verified the auditor's reference fingerprint against its sealed value.

The sample design, quotas and draw rules are in the [independent acceptance registration](../../evals/oracle-acceptance/README.md).
