"""Offline OCPA replay: connected process executions led by the order line.

OCPA is MIT. Pinned in requirements-ocpa.lock (Python 3.11). Shared parties
(customer, vendor) are removed before OCPA sees the log, so two orders that
only share a customer never merge. Each execution's lead order line must own
exactly the events Oracle attaches to that line.
  python ocpa_executions.py IN.json OUT.json
"""

from __future__ import annotations

import json
import sys
import tempfile
from importlib.metadata import version

# Shared hubs: parties and SKUs. Walking through either would join unrelated
# orders (plan 2.3: never traverse party identity or a shared SKU).
PARTY_TYPES = {"customer", "vendor", "sku"}


def to_ocel1(doc: dict) -> tuple[dict, int]:
    """OCEL 2.0 JSON -> OCEL 1.0 JSON, dropping party objects. Lossless for
    event-object membership on non-party objects (qualifiers kept in a map)."""
    types = {o["id"]: o["type"] for o in doc["objects"]}
    excluded = sum(1 for t in types.values() if t in PARTY_TYPES)
    events = {}
    for e in doc["events"]:
        omap = [
            r["objectId"]
            for r in e["relationships"]
            if types.get(r["objectId"]) not in PARTY_TYPES
        ]
        events[e["id"]] = {
            "ocel:activity": e["type"],
            "ocel:timestamp": e["time"],
            "ocel:omap": omap,
            "ocel:vmap": {},
        }
    objects = {
        oid: {"ocel:type": t, "ocel:ovmap": {}}
        for oid, t in types.items()
        if t not in PARTY_TYPES
    }
    return {
        "ocel:global-event": {},
        "ocel:global-object": {},
        "ocel:global-log": {
            "ocel:attribute-names": [],
            "ocel:object-types": sorted(set(types.values()) - PARTY_TYPES),
        },
        "ocel:events": events,
        "ocel:objects": objects,
    }, excluded


def main() -> None:
    from ocpa.objects.log.importer.ocel import factory

    doc = json.load(open(sys.argv[1]))
    ocel1, excluded = to_ocel1(doc)
    with tempfile.NamedTemporaryFile("w", suffix=".jsonocel", delete=False) as fh:
        json.dump(ocel1, fh)
    log = factory.apply(
        fh.name,
        parameters={
            "execution_extraction": "leading_type",
            "leading_type": "order_line",
        },
    )
    # Each execution led by one order line must (a) contain every event that
    # names that line and (b) never touch another sales order.
    df = log.log.log
    line_rows: dict[str, set[int]] = {}
    for idx, lines in df["order_line"].items():
        for ln in lines:
            line_rows.setdefault(ln, set()).add(idx)
    mism = 0
    led = 0
    for i, ex in enumerate(log.process_executions):
        leads = [o[1] for o in log.process_execution_objects[i] if o[0] == "order_line"]
        if len(leads) != 1:
            continue
        led += 1
        rows = set(ex)
        lead = leads[0]
        own_order = lead.split("|")[2].split("#")[0]
        orders = {o.split("|")[2] for r in rows for o in df.at[r, "order"]}
        if not line_rows.get(lead, set()) <= rows or orders - {own_order}:
            mism += 1
    json.dump(
        {
            "tool": "ocpa",
            "version": version("ocpa"),
            "executions": led,
            "mismatches": mism,
            "excluded_party_objects": excluded,
        },
        open(sys.argv[2], "w"),
        indent=1,
        sort_keys=True,
    )


if __name__ == "__main__":
    main()
