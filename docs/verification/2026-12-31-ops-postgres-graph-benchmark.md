---
summary: Stage 6.2 live traversal benchmark passed the p95 and p99 latency gates on 16 GB Ashburn Postgres under concurrent load.
kind: proof
status: current
read-when: Checking the Stage 6.2 traversal benchmark or the Stage 8.3 FalkorDB retirement gate.
---

# Stage 6.2 live Postgres traversal benchmark

Measured on December 31, 2026 (EST). Tracking issue [#3330](https://github.com/u2giants/theoracle/issues/3330).

## Environment and load

- Dedicated 16 GB Hetzner Cloud Ashburn Postgres 18.7 with `shared_buffers=4GB`, `effective_cache_size=11GB`, `maintenance_work_mem=1GB`, `work_mem=32MB`, and `random_page_cost=1.1`.
- TLS and SCRAM-SHA-256 over Hetzner Private Network, with under 0.4 ms round-trip latency from the application host.
- The healthy `oracle-worker` ran on the application host using `ghcr.io/u2giants/theoracle-brain:d49d779da17cc915d1ddae9d3f52b39172eb0941`. A bundled `pgBackRest` full backup of the 34 GB database ran concurrently on the database host.

## Fixture and harness

`ops.eval.benchmark_traversal` used `fanout=200`, `workers=4`, and `rounds=20` at each hop depth, for 80 queries per depth. Slack and closed-order pruning left 129 exposed paths per hop. Each hop applied the `ops.evidence_access` access check. The disposable benchmark database was dropped immediately afterward.

## Measured latency

| Hops | p50 (ms) | p95 (ms) | p99 (ms) |
|---:|---:|---:|---:|
| 2 | 76.01 | 138.09 | 168.66 |
| 3 | 40.06 | 142.64 | 200.71 |
| 4 | 75.75 | 112.30 | 142.38 |
| 5 | 121.86 | 166.05 | 174.80 |
| 6 | 99.22 | 140.41 | 196.53 |

**PASS at every hop depth.** The worst p95 was 166.05 ms at five hops against a 250 ms limit. The worst p99 was 200.71 ms at three hops against a 600 ms limit.

This pass clears the traversal latency gate for retiring `oracle-falkordb` in [Stage 8.3](../../plan_oracle_greenfield_operational_brain.md#status--read-this-first), after Stage 8.2 live acceptance passes and the Stage 8.3 prerequisites are met.
