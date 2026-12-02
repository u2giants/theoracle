"""Offline PM4Py replay: object-type directly-follows counts from OCEL 2.0 JSON.

PM4Py is AGPL-3.0: offline diagnostic only, never imported by the brain
image. Pinned in requirements-pm4py.lock (Python 3.12).
  python pm4py_dfg.py IN.json OUT.json
Tied timestamps are ordered by activity name, then event id (Oracle's
convention), before PM4Py sees them, so both count the same way.
"""

from __future__ import annotations

import json
import sys
from importlib.metadata import version

import pm4py


def main() -> None:
    src, out = sys.argv[1], sys.argv[2]
    doc = json.load(open(src))
    ocel = pm4py.read_ocel2_json(src)
    rel = ocel.relations.sort_values(
        ["ocel:type", "ocel:oid", "ocel:timestamp", "ocel:activity", "ocel:eid"]
    )
    counts: dict[str, int] = {}
    for (otype, _oid), grp in rel.groupby(["ocel:type", "ocel:oid"], sort=True):
        acts = list(grp["ocel:activity"])
        for a, b in zip(acts, acts[1:], strict=False):
            key = f"{otype}|{a}|{b}"
            counts[key] = counts.get(key, 0) + 1
    ocdfg = pm4py.discover_ocdfg(ocel)
    lib = {}
    for otype, edges in ocdfg["edges"]["event_couples"].items():
        for (a, b), couples in edges.items():
            lib[f"{otype}|{a}|{b}"] = len(couples)
    json.dump(
        {
            "tool": "pm4py",
            "version": version("pm4py"),
            "events": len(doc["events"]),
            "dfg": counts,
            "pm4py_ocdfg_event_couples": lib,
        },
        open(out, "w"),
        sort_keys=True,
        indent=1,
    )


if __name__ == "__main__":
    main()
