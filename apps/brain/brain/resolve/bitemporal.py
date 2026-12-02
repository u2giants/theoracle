"""Deterministic bi-temporal relation expiry (#768 Step 3.3). Zero model calls.

For every ``rel_type`` marked ``exclusive_per_subject`` in
``cmap.relation_cardinality``, the subject (``from_mention -> entity``) can
hold one target at a time:

* **corroboration** — same subject, same target: both stay active;
* **replacement** — a different target from a live source with a strictly
  newer non-null ``source.effective_date``: the older edge gets
  ``valid_to = newer date`` and ``superseded_by_relation_id = newer edge``;
* otherwise (dates tie, overlap, or either is missing): both stay active and
  one ``cmap.contradiction`` is recorded instead of guessing.

The whole state is recomputed from scratch each run, so retracting the
superseding source restores its predecessor. ``retracted_at`` mirrors the
source's retraction and never touches ``relation.status`` (028 replays it).
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

logger = logging.getLogger(__name__)


def sync_relation_retraction(conn: Any) -> int:
    """Copy source retraction onto relations (set and clear); return rows changed."""
    changed = conn.execute(
        "UPDATE cmap.relation r SET retracted_at = s.retracted_at "
        "FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
        "WHERE c.id = r.chunk_id AND r.retracted_at IS DISTINCT FROM s.retracted_at"
    ).rowcount
    conn.execute(
        "UPDATE cmap.relation r SET valid_from = s.effective_date "
        "FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
        "WHERE c.id = r.chunk_id AND r.valid_from IS DISTINCT FROM s.effective_date"
    )
    return int(changed)


def _record_contradiction(
    conn: Any, older: dict[str, Any], newer: dict[str, Any]
) -> bool:
    a, b = sorted([older["id"], newer["id"]])
    exists = conn.execute(
        "SELECT 1 FROM cmap.contradiction WHERE "
        "(relation_a = %s AND relation_b = %s) OR (relation_a = %s AND relation_b = %s)",
        (a, b, b, a),
    ).fetchone()
    if exists:
        return False
    conn.execute(
        "INSERT INTO cmap.contradiction (relation_a, relation_b, kind, summary, status) "
        "VALUES (%s, %s, 'true_contradiction', %s, 'open')",
        (
            a,
            b,
            f"Sources name different {older['rel_type']} targets for one subject "
            "without a strictly newer dated source; both are kept.",
        ),
    )
    return True


def expire_exclusive_relations(conn: Any) -> dict[str, int]:
    """Recompute expiry for exclusive predicates; does not commit."""
    stats = {
        "retraction_synced": 0,
        "expired": 0,
        "corroborated": 0,
        "contradictions": 0,
    }
    stats["retraction_synced"] = sync_relation_retraction(conn)
    exclusive = [
        str(r[0])
        for r in conn.execute(
            "SELECT rel_type FROM cmap.relation_cardinality "
            "WHERE cardinality = 'exclusive_per_subject'"
        ).fetchall()
    ]
    # Recompute from scratch: clear every machine expiry, then re-derive.
    conn.execute(
        "UPDATE cmap.relation SET valid_to = NULL, superseded_by_relation_id = NULL "
        "WHERE valid_to IS NOT NULL OR superseded_by_relation_id IS NOT NULL"
    )
    if not exclusive:
        return stats
    rows = conn.execute(
        "SELECT r.id::text, r.rel_type, fm.entity_id::text, tm.entity_id::text, "
        "s.effective_date "
        "FROM cmap.relation r "
        "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
        "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
        "JOIN cmap.chunk c ON c.id = r.chunk_id "
        "JOIN cmap.source s ON s.id = c.source_id "
        "WHERE r.rel_type = ANY(%s) AND r.retracted_at IS NULL "
        "AND s.retracted_at IS NULL AND r.status = 'current' "
        "AND fm.entity_id IS NOT NULL AND tm.entity_id IS NOT NULL "
        "ORDER BY r.rel_type, fm.entity_id, s.effective_date NULLS FIRST, r.id",
        (exclusive,),
    ).fetchall()
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for rel_id, rel_type, subject, target, effective in rows:
        groups.setdefault((str(rel_type), str(subject)), []).append(
            {"id": rel_id, "rel_type": rel_type, "target": target, "date": effective}
        )
    for edges in groups.values():
        targets = {edge["target"] for edge in edges}
        if len(targets) == 1:
            stats["corroborated"] += len(edges) - 1
            continue
        dated: list[date] = [e["date"] for e in edges if e["date"] is not None]
        latest = max(dated) if dated else None
        current = [e for e in edges if latest is not None and e["date"] == latest]
        current_targets = {e["target"] for e in current}
        if latest is None or len(current_targets) > 1:
            # Tie at the newest date, or undated: never guess.
            pool = current if current else edges
            first = pool[0]
            for other in pool[1:]:
                if other["target"] != first["target"]:
                    stats["contradictions"] += _record_contradiction(conn, first, other)
            continue
        winner = current[0]
        for edge in edges:
            if edge["target"] == winner["target"]:
                continue
            if edge["date"] is None:
                # Undated loser: cannot prove it is older.
                stats["contradictions"] += _record_contradiction(conn, edge, winner)
                continue
            conn.execute(
                "UPDATE cmap.relation SET valid_to = %s, superseded_by_relation_id = %s "
                "WHERE id = %s",
                (winner["date"], winner["id"], edge["id"]),
            )
            stats["expired"] += 1
    logger.info("expire_exclusive_relations %s", stats)
    return stats
