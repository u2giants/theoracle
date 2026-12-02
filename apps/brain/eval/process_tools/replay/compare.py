"""Compare Oracle's miner with the offline PM4Py / OCPA outputs (aggregate only).

  DATABASE_URL=... uv run python eval/process_tools/replay/compare.py \
      PM4PY.json OCPA.json OUT.json
Uses the same database the fixture or export came from. Exact equality is
required on the fixture; on real data differences are diagnostic counts.
"""

from __future__ import annotations

import json
import sys

import psycopg

from brain.config import get_settings
from brain.process_mining import MINER_VERSION, discover, load_cases


def main() -> None:
    pm, oc, out = (
        json.load(open(sys.argv[1])),
        json.load(open(sys.argv[2])),
        sys.argv[3],
    )
    ours: dict[str, int] = {}
    with psycopg.connect(get_settings().database_url) as conn:
        for ot in ("order", "order_line"):
            cases, _ = load_cases(conn, ot, None)
            for e in discover(cases, list(cases))["dfg_edges"]:
                ours[f"{ot}|{e['from']}|{e['to']}"] = e["occurrences"]
    theirs = {
        k: v for k, v in pm["dfg"].items() if k.split("|")[0] in ("order", "order_line")
    }
    dfg_diff = sorted(
        k for k in set(ours) | set(theirs) if ours.get(k) != theirs.get(k)
    )
    report = {
        "miner_version": MINER_VERSION,
        "pm4py_version": pm["version"],
        "ocpa_version": oc["version"],
        "dfg_edges_compared": len(set(ours) | set(theirs)),
        "dfg_mismatches": len(dfg_diff),
        "dfg_mismatch_keys": dfg_diff[:20],
        "ocpa_executions": oc["executions"],
        "ocpa_execution_mismatches": oc["mismatches"],
        "ocpa_shared_party_excluded": oc["excluded_party_objects"],
    }
    json.dump(report, open(out, "w"), indent=1, sort_keys=True)
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
