"""Offline party-match candidate report (#768 Step 3.4). No Splink import.

Pure helpers shared by ``run_splink.py`` and the isolation test. This module
never touches a database and never merges anything: it only builds, checks
and expires a private, disposable candidate report.

Rules (plan Step 3.4):
* Exact authoritative IDs and existing aliases are matched first; only the
  records left over are compared.
* Blocking is by compatible party type (Vendor with Vendor, Customer with
  Customer).
* A name match alone is never a candidate: at least one independent field
  (domain or address) must agree, and a conflicting trusted ID vetoes the pair.
* The report is keyed by snapshot digest, pair IDs and model version, and
  expires when any of its evidence is retracted or the graph version changes.
  Reruns drop withdrawn evidence before comparing.
* The report may only be written outside the repository.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[5]
INDEPENDENT_FIELDS = ("domain", "address")
_PUNCT = re.compile(r"[^a-z0-9 ]+")
_SUFFIX = re.compile(
    r"\b(co|corp|inc|ltd|llc|limited|company|factory|trading|industrial)\b"
)


@dataclass(frozen=True)
class Party:
    """One unmatched vendor or customer record."""

    id: str
    party_type: str
    name: str
    trusted_id: str | None = None
    aliases: frozenset[str] = frozenset()
    domain: str | None = None
    address: str | None = None
    evidence_ids: frozenset[str] = field(default_factory=frozenset)


def norm_name(name: str) -> str:
    text = _PUNCT.sub(" ", name.lower())
    return " ".join(_SUFFIX.sub(" ", text).split())


def snapshot_digest(parties: Iterable[Party]) -> str:
    rows = sorted(
        (
            p.id,
            p.party_type,
            p.name,
            p.trusted_id,
            p.domain,
            p.address,
            sorted(p.evidence_ids),
        )
        for p in parties
    )
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def drop_withdrawn(parties: Iterable[Party], withdrawn: set[str]) -> list[Party]:
    """Rerun input: remove withdrawn evidence; a party left with none is gone."""
    kept = []
    for p in parties:
        ev = p.evidence_ids - withdrawn
        if p.evidence_ids and not ev:
            continue
        kept.append(
            Party(
                p.id,
                p.party_type,
                p.name,
                p.trusted_id,
                p.aliases,
                p.domain,
                p.address,
                frozenset(ev),
            )
        )
    return kept


def exact_pairs(parties: list[Party]) -> set[tuple[str, str]]:
    """Pairs already settled by a shared trusted ID or a shared alias."""
    out: set[tuple[str, str]] = set()
    for i, a in enumerate(parties):
        for b in parties[i + 1 :]:
            if a.party_type != b.party_type:
                continue
            same_id = a.trusted_id and a.trusted_id == b.trusted_id
            aliases_a = {norm_name(x) for x in a.aliases} - {""}
            aliases_b = {norm_name(x) for x in b.aliases} - {""}
            alias_hit = (
                norm_name(a.name) in aliases_b
                or norm_name(b.name) in aliases_a
                or bool(aliases_a & aliases_b)
            )
            if same_id or alias_hit:
                out.add(tuple(sorted((a.id, b.id))))
    return out


def agreeing_fields(a: Party, b: Party) -> list[str]:
    return [
        f
        for f in INDEPENDENT_FIELDS
        if getattr(a, f) and getattr(a, f) == getattr(b, f)
    ]


def eligible(a: Party, b: Party) -> bool:
    """Same party type, no conflicting trusted IDs, an independent field agrees."""
    if a.party_type != b.party_type:
        return False
    if a.trusted_id and b.trusted_id and a.trusted_id != b.trusted_id:
        return False
    return bool(agreeing_fields(a, b))


def deterministic_pairs(parties: list[Party]) -> set[tuple[str, str]]:
    """Multi-field comparator baseline: same normalized name AND a field agrees."""
    out = set()
    for i, a in enumerate(parties):
        for b in parties[i + 1 :]:
            if eligible(a, b) and norm_name(a.name) == norm_name(b.name):
                out.add(tuple(sorted((a.id, b.id))))
    return out


def build_report(
    parties: list[Party],
    scored: Iterable[tuple[str, str, float]],
    *,
    graph_version: int,
    model_version: str,
    threshold: float = 0.9,
) -> dict[str, Any]:
    """Keep only eligible, not-already-exact pairs above ``threshold``."""
    by_id = {p.id: p for p in parties}
    settled = exact_pairs(parties)
    candidates = []
    for left, right, score in scored:
        pair = tuple(sorted((left, right)))
        a, b = by_id.get(pair[0]), by_id.get(pair[1])
        if a is None or b is None or pair in settled or score < threshold:
            continue
        if not eligible(a, b):
            continue
        reasons = agreeing_fields(a, b)
        name = norm_name(a.name)
        if name and name == norm_name(b.name):
            reasons.insert(0, "name")
        candidates.append(
            {
                "pair": list(pair),
                "score": round(float(score), 4),
                "reasons": reasons,
                "evidence_ids": sorted(a.evidence_ids | b.evidence_ids),
            }
        )
    return {
        "snapshot_digest": snapshot_digest(parties),
        "graph_version": graph_version,
        "model_version": model_version,
        "proposal_only": True,  # never a merge
        "candidates": candidates,
    }


def is_expired(
    report: dict[str, Any], *, graph_version: int, retracted: set[str]
) -> bool:
    if report["graph_version"] != graph_version:
        return True
    return any(set(c["evidence_ids"]) & retracted for c in report["candidates"])


def write_private(report: dict[str, Any], path: Path) -> Path:
    """Write the report; refuse any path inside the (public) repository."""
    target = path.resolve()
    if target == REPO_ROOT or REPO_ROOT in target.parents:
        raise ValueError("candidate reports are private: write outside the repo")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, indent=1))
    return target


def score_pairs(
    predicted: set[tuple[str, str]], labels: dict[tuple[str, str], bool]
) -> dict[str, Any]:
    """Precision / recall / missed / false merges on labeled pairs only."""
    true = {p for p, ok in labels.items() if ok}
    judged = {p for p in predicted if p in labels}
    tp = len(judged & true)
    fp = len(judged - true)
    fn = len(true - predicted)
    return {
        "precision": round(tp / (tp + fp), 4) if tp + fp else None,
        "recall": round(tp / (tp + fn), 4) if tp + fn else None,
        "missed": fn,
        "false_merges": fp,
    }
