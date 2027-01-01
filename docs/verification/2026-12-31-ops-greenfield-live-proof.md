---
summary: Oracle v4 Stage 8.2 live acceptance, paired serving revision, privacy checks, and Ashburn master spine reconciliation.
kind: proof
status: done
read-when: verifying Stage 8.2 or preparing the Stage 8.3 cutover
---

# Oracle v4 Stage 8.2 live acceptance

The supplied live acceptance record for #3332 pairs the [Vercel serving revision](https://oracle.designflow.app/version.json) with the healthy Coolify services `oracle-api` and `oracle-worker` at `62ca0f5161fa4755552d027942d8e649d5fb7e37` (#3388). Coolify deploy `ipqngag6s9lhsprfhc7kczm8` reported both services healthy.

## Acceptance suites

The official `ops.eval.live_acceptance` run exited **0**.

| Suite | Live result |
| --- | --- |
| `golden_operational_accuracy` | 54/54 (100.0%) vs. legacy 0/54, 0 errors, 0 unauthorized disclosures. p50 0.256 s, p95 1.139 s against the ≤ 8.0 s gate. |
| `duplicate_message_replay` | Passed with 0 duplicate observations or obligations. |
| `bitemporal_historical_edit` | Passed. A historical edit preserved valid-time and known-time results. |
| `human_correction` | Passed. A correction with a reason superseded the targeted belief and transferred to related answers. |
| `last_copy_and_rights_change` | Passed with 0 disclosures after last-copy deletion or a mid-flight `rights_version` advance. |

The 54 questions covered `trace_work` (18/18), `mandarin_lexical` (6/6), `mandarin_semantic` (6/6), `stuck_sample` (4/4), `stuck_approval` (4/4), `slack_multi_hop` (6/6, real `item → order_line → sales_order` traversal), and `not_known` (10/10, honest abstention).

Stage 8.1 kept historical backfill on Arm C and obligation tracking forward-only under the [Stage 5.3 trial](../../evals/bakeoffs/2026-12-31-ops-four-arm-trial.md). The live `ops.job` count was 0, with 0 raw message strings.

## Reconciled spine

`ops.spine.runner` on `b81c32eb` completed in 92.46 s against Ashburn Postgres 18.7.

| Record | Count |
| --- | ---: |
| `ops.node` (14 POP kinds) | 188,075 |
| `ops.identifier` | 208,664 |
| `ops.event` | 305,387 |
| `ops.expectation_version` | 946 |
| `ops.role_assignment` | 226 |
| `ops.edge` (86,183 BLOCKS, 43,966 FULFILLS, 4,267 SUPPLIES) | 134,416 |
| `ops.finding` | 5,454 |

The sealed evidence archive is outside Git at `Dropbox/ai/bake-offs/theoracle/2026-12-31-stage82-live-acceptance-proof.zip`. Its SHA-256 prefix is `7e490360881fda03`.
