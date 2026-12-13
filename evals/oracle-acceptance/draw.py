"""Deterministic A2 selection (plan_oracle_evidence_refactor.md, sampling contract).

Algorithm ``a2-draw-2``. Standard library only, so anyone holding the sealed
inventory, the quotas and the revealed seed can replay a draw.

Inventory: one JSON object per line, ``family_id`` (stable), ``groups`` (quota
tags), ``category`` (optional, for capped categories), ``links`` (order or
conversation keys that must not appear in two selected families) and
``excluded`` (a documented reason, when ineligible).

Spec: ``{"size": n, "quotas": [[group, minimum], ...], "caps": {category: n},
"locked_links": [...]}``. The optional ``locked_links`` carries the cumulative
locks from the preceding partition.
"""

from __future__ import annotations

import hashlib
import json
import sys

VERSION = "a2-draw-2"


def rank_key(seed: str, family_id: str) -> str:
    return hashlib.sha256(seed.encode() + b"\x00" + family_id.encode()).hexdigest()


def commitment(seed: str) -> str:
    return hashlib.sha256(seed.encode()).hexdigest()


def draw(records: list[dict], spec: dict, seed: str, locked: set[str] | None = None) -> dict:
    """Select up to ``size`` families; report shortfalls instead of shrinking."""
    ids = [r["family_id"] for r in records]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate family_id in inventory")
    locked = set(spec.get("locked_links", ())).union(locked or ())
    excluded = [[r["family_id"], r["excluded"]] for r in records if r.get("excluded")]
    pool = sorted(
        (r for r in records if not r.get("excluded")),
        key=lambda r: rank_key(seed, r["family_id"]),
    )
    caps = dict(spec.get("caps", {}))
    selected: list[dict] = []
    taken: set[str] = set()

    def fits(r: dict) -> bool:
        if r["family_id"] in taken or locked & set(r.get("links", [])):
            return False
        category = r.get("category")
        return category not in caps or sum(s.get("category") == category for s in selected) < caps[category]

    def take(r: dict) -> None:
        selected.append(r)
        taken.add(r["family_id"])
        locked.update(r.get("links", []))

    quotas = spec.get("quotas", [])
    counts = dict.fromkeys((group for group, _ in quotas), 0)
    # Most constrained first (supply per required case), then registered order.
    order = sorted(
        range(len(quotas)),
        key=lambda i: (
            sum(quotas[i][0] in r.get("groups", []) for r in pool) / max(quotas[i][1], 1),
            i,
        ),
    )
    for i in order:
        group, minimum = quotas[i]
        while len(selected) < spec["size"] and counts[group] < minimum:
            unmet = {tag for tag, target in quotas if counts[tag] < target}
            candidate = max(
                (r for r in pool if group in r.get("groups", ()) and fits(r)),
                key=lambda r: len(unmet.intersection(r.get("groups", ()))),
                default=None,
            )
            if candidate is None:
                break
            take(candidate)
            for tag in counts.keys() & set(candidate.get("groups", ())):
                counts[tag] += 1
    for r in pool:
        if len(selected) >= spec["size"]:
            break
        if fits(r):
            take(r)

    short = {
        group: minimum - have
        for group, minimum in quotas
        if (have := sum(group in s.get("groups", []) for s in selected)) < minimum
    }
    if len(selected) < spec["size"]:
        short["_size"] = spec["size"] - len(selected)
    return {
        "algorithm": VERSION,
        "seed_commitment": commitment(seed),
        "selected": [r["family_id"] for r in selected],
        "reserves": [r["family_id"] for r in pool if r["family_id"] not in taken],
        "excluded": sorted(excluded),
        "locked_links": sorted(locked),
        "shortfalls": short,
    }


if __name__ == "__main__":  # draw.py inventory.jsonl spec.json seed.txt
    inventory, spec_path, seed_path = sys.argv[1:4]
    with open(inventory, encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    with open(spec_path, encoding="utf-8") as fh:
        wanted = json.load(fh)
    with open(seed_path, encoding="utf-8") as fh:
        print(json.dumps(draw(rows, wanted, fh.read().strip()), indent=1))
