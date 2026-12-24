---
summary: "Offline replay of Oracle process mining with PM4Py and OCPA: tool versions, licences and steps (#768 Step 9.1)."
kind: ops
status: current
read-when: "running or changing the independent process replay checks"
---

# Independent process replay (#768 Step 9.1)

Offline cross-checks of Oracle's process miner. Never part of the serving image.

| Tool | Version | License | Python | Checks |
|---|---|---|---|---|
| PM4Py | 2.7.23.16 | AGPL-3.0 (diagnostic use only) | 3.12 | directly-follows counts per object type |
| OCPA | 1.3.4 | MIT | 3.11 | connected executions led by the order line |

Steps (each tool in its own environment from its lock file):

1. `export_fixture.py OUT.json` (brain env, disposable DB) builds the synthetic
   fixture and exports OCEL 2.0 JSON. For real data, export with
   `brain.extract.events.export_ocel` into the private notes folder instead.
2. `pm4py_dfg.py OUT.json PM4PY.json` and `ocpa_executions.py OUT.json OCPA.json`.
3. `compare.py PM4PY.json OCPA.json REPORT.json` (brain env, same DB).

Conventions: tied timestamps are ordered by activity name then event id.
OCPA input drops customer, vendor and SKU objects so executions never join
orders through a shared party or SKU. Only aggregate counts go in Git.
