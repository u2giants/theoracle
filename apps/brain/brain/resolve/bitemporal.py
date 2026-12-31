"""Maintain deterministic relation intervals and unresolved conflicts (#768 Step 3.3)."""

from __future__ import annotations

import logging
from itertools import combinations, groupby
from typing import Any

logger = logging.getLogger(__name__)

_CONFLICT_SUFFIX = (
    " targets for one subject without a strictly newer dated source; both are kept."
)
_AUTO_RESOLUTION = "No longer an unresolved exclusive-relation conflict."


# Relations (or sources) per statement of the syncs below.
RETRACTION_BATCH = 1000


_FROM_SOURCE = "FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id WHERE c.id = r.chunk_id "
_RETRACTION_DIFFERS = "r.retracted_at IS DISTINCT FROM s.retracted_at"
_UNDATED = "(r.valid_from IS NULL AND s.effective_date IS NOT NULL)"


def _sync(conn: Any, change: str, needed: str, scope: str, keys: list[str]) -> int:
    return sum(
        int(
            conn.execute(
                f"UPDATE cmap.relation r SET {change} {_FROM_SOURCE}"
                f"AND {needed} AND {scope} = ANY(%s::uuid[])",
                (keys[start : start + RETRACTION_BATCH],),
            ).rowcount
        )
        for start in range(0, len(keys), RETRACTION_BATCH)
    )


def _sync_retraction(conn: Any, scope: str, keys: list[str]) -> int:
    return _sync(conn, "retracted_at = s.retracted_at", _RETRACTION_DIFFERS, scope, keys)


def _out_of_step(conn: Any) -> tuple[list[str], list[str]]:
    """Relations whose retraction differs from their source's, and undated ones.

    #1921: comparing every relation by index probe passes the 2-minute limit.
    Find the differing rows in one pass, then update them by key.
    """
    from brain.db import index_only_pass
    from brain.graph.project import bulk_read  # project imports this module

    # #1920: of the passages only the source is asked, which a small index holds.
    with bulk_read(conn), index_only_pass(conn):
        rows = conn.execute(
            f"SELECT r.id::text, {_RETRACTION_DIFFERS}, {_UNDATED} FROM cmap.relation r "
            "JOIN cmap.chunk c ON c.id = r.chunk_id "
            "JOIN cmap.source s ON s.id = c.source_id "
            f"WHERE {_RETRACTION_DIFFERS} OR {_UNDATED}"
        ).fetchall()
    return [row[0] for row in rows if row[1]], [row[0] for row in rows if row[2]]


def sync_relation_retraction(conn: Any, source_ids: list[str] | None = None) -> int:
    """Mirror source retraction onto relations, optionally for just the affected sources."""
    if source_ids is not None:
        return _sync_retraction(conn, "s.id", source_ids)
    return _sync_retraction(conn, "r.id", _out_of_step(conn)[0])


def _sync_conflicts(conn: Any, desired: dict[tuple[str, str], str]) -> int:
    """Reconcile resolver-owned conflicts and preserve manually resolved pairs."""
    rows = conn.execute(
        "SELECT ct.id, ct.relation_a::text, ct.relation_b::text, "
        "ct.status, ct.resolution, "
        "ct.kind = 'true_contradiction' AND ct.summary = "
        "('Sources name different ' || a.rel_type || %s) "
        "FROM cmap.contradiction ct JOIN cmap.relation a ON a.id = ct.relation_a",
        (_CONFLICT_SUFFIX,),
    ).fetchall()
    close_ids = []
    reopen_ids = []
    for row_id, a, b, status, resolution, owned in rows:
        pair = tuple(sorted((a, b)))
        if pair in desired:
            if owned and status == "resolved" and resolution == _AUTO_RESOLUTION:
                reopen_ids.append(row_id)
        elif owned and status == "open":
            close_ids.append(row_id)
    for _, a, b, *_ in rows:
        desired.pop(tuple(sorted((a, b))), None)
    if close_ids:
        conn.execute(
            "UPDATE cmap.contradiction SET status = 'resolved', resolution = %s "
            "WHERE id = ANY(%s::uuid[]) AND status = 'open'",
            (_AUTO_RESOLUTION, close_ids),
        )
    if reopen_ids:
        conn.execute(
            "UPDATE cmap.contradiction SET status = 'open', resolution = NULL "
            "WHERE id = ANY(%s::uuid[]) AND status = 'resolved' AND resolution = %s",
            (reopen_ids, _AUTO_RESOLUTION),
        )
    if desired:
        conn.execute(
            "INSERT INTO cmap.contradiction (relation_a, relation_b, kind, summary) "
            "SELECT a, b, 'true_contradiction', summary "
            "FROM unnest(%s::uuid[], %s::uuid[], %s::text[]) AS conflicts(a, b, summary)",
            ([a for a, _ in desired], [b for _, b in desired], list(desired.values())),
        )
    return len(desired) + len(reopen_ids)


def expire_exclusive_relations(conn: Any) -> dict[str, int]:
    """Recompute machine-owned expiry and conflicts without rewriting stable rows."""
    differing, undated = _out_of_step(conn)
    stats = {
        "retraction_synced": _sync_retraction(conn, "r.id", differing),
        # In batches: as one statement it passed the 2-minute limit, which failed
        # the linking run in its last step (2026-12-25).
        "valid_from_initialized": _sync(
            conn, "valid_from = s.effective_date", _UNDATED, "r.id", undated
        ),
        "expired": 0,
        "corroborated": 0,
        "contradictions": 0,
    }
    rows = conn.execute(
        "SELECT r.id::text, r.rel_type, cardinality, fm.entity_id, tm.entity_id, "
        "r.valid_from "
        "FROM cmap.relation r "
        "JOIN cmap.relation_cardinality rc ON rc.rel_type = r.rel_type "
        "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
        "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
        "WHERE cardinality IN ('exclusive_per_subject', 'exclusive_per_pair') "
        "AND r.retracted_at IS NULL AND r.status = 'current' "
        "AND (r.valid_to IS NULL OR r.expiry_managed) "
        "AND fm.entity_id IS NOT NULL AND tm.entity_id IS NOT NULL "
        "ORDER BY r.valid_from DESC NULLS LAST, r.id"
    ).fetchall()
    groups: dict[tuple[Any, ...], list[tuple[Any, ...]]] = {}
    for rel_id, rel_type, cardinality, subject, target, effective in rows:
        key = (
            rel_type,
            subject,
            target if cardinality == "exclusive_per_pair" else None,
        )
        groups.setdefault(key, []).append((rel_id, target, effective))

    expiry = {}
    conflicts = {}
    for (rel_type, _, pair_target), edges in groups.items():
        # The two nearest distinct targets suffice: subject exclusivity needs
        # the next different target, pair exclusivity the next assertion of the pair.
        following: list[tuple[Any, ...]] = []
        active = []
        for effective, bucket in groupby(edges, key=lambda edge: edge[2]):
            current = list(bucket)
            for rel_id, target, _ in current:
                successor = next(
                    (
                        edge
                        for edge in following
                        if pair_target is not None or edge[1] != target
                    ),
                    None,
                )
                if effective is not None and successor is not None:
                    expiry[rel_id] = (successor[2], successor[0])
                else:
                    active.append((rel_id, target, effective))
            if effective is not None:
                nearest = {}
                for edge in current + following:
                    nearest.setdefault(edge[1], edge)
                    if len(nearest) == 2:
                        break
                following = list(nearest.values())

        counts: dict[Any, int] = {}
        for _, target, _ in active:
            counts[target] = counts.get(target, 0) + 1
        stats["corroborated"] += len(active) - len(counts)
        if len(counts) > 1:
            for (a, target_a, date_a), (b, target_b, date_b) in combinations(active, 2):
                if target_a != target_b and (
                    date_a == date_b or None in (date_a, date_b)
                ):
                    conflicts[tuple(sorted((a, b)))] = (
                        f"Sources name different {rel_type}{_CONFLICT_SUFFIX}"
                    )

    if expiry:
        dates, successors = zip(*expiry.values(), strict=True)
        conn.execute(
            "UPDATE cmap.relation r SET valid_to = e.ends, "
            "superseded_by_relation_id = e.successor, expiry_managed = true "
            "FROM unnest(%s::uuid[], %s::date[], %s::uuid[]) AS e(id, ends, successor) "
            "WHERE r.id = e.id AND (r.valid_to IS NULL OR r.expiry_managed) "
            "AND (r.valid_to, r.superseded_by_relation_id) IS DISTINCT FROM (e.ends, e.successor)",
            (list(expiry), list(dates), list(successors)),
        )
    conn.execute(
        "UPDATE cmap.relation SET valid_to = NULL, superseded_by_relation_id = NULL, "
        "expiry_managed = false WHERE expiry_managed AND NOT (id = ANY(%s::uuid[]))",
        (list(expiry),),
    )
    stats["expired"] = len(expiry)
    stats["contradictions"] = _sync_conflicts(conn, conflicts)
    logger.info("expire_exclusive_relations %s", stats)
    return stats
