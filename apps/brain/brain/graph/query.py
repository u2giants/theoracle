"""Typed read templates over the ``company`` graph (plan step 7).

Every function below is a fixed template; no caller can pass Cypher.
"""

from __future__ import annotations

import json
from typing import Any

from brain.config import Settings
from brain.graph.project import connect


def impact_edges(
    ids: list[str],
    settings: Settings,
) -> list[list[Any]]:
    """Return explicit dependencies in impact direction, plus stated exceptions."""
    if not ids:
        return []
    graph = connect(settings)
    downstream = graph.query(
        "MATCH (a:Entity)-[r]->(b:Entity) WHERE a.id IN $ids "
        "AND type(r) IN ['PRECEDES', 'HANDS_OFF_TO', 'PERFORMS', 'OWNS', 'EXCEPT_WHEN'] "
        "RETURN a.id, b.id, b.name, type(r), r.source_refs "
        "ORDER BY a.id, type(r), b.id LIMIT 100",
        {"ids": ids},
    ).result_set
    dependent = graph.query(
        "MATCH (a:Entity)<-[r]-(b:Entity) WHERE a.id IN $ids "
        "AND type(r) IN ['DEPENDS_ON', 'USES', 'BLOCKED_BY'] "
        "RETURN a.id, b.id, b.name, type(r), r.source_refs "
        "ORDER BY a.id, type(r), b.id LIMIT 100",
        {"ids": ids},
    ).result_set
    return downstream + dependent


def linked_things(
    ids: list[str],
    rel_types: list[str],
    entity_types: list[str],
    limit: int = 100,
    settings: Settings | None = None,
) -> list[dict[str, Any]]:
    """Things tied to any of ``ids`` either way round, best supported first.

    ``limit`` applies to each entity type, so a common type cannot crowd out
    a rare one. One row per link; ``chunk_ids`` are the passages that state it.
    """
    graph = connect(settings)
    out: list[dict[str, Any]] = []
    for entity_type in entity_types:
        result = graph.query(
            "MATCH (a:Entity)-[r]-(b:Entity) WHERE a.id IN $ids AND NOT b.id IN $ids "
            "AND type(r) IN $rels AND b.type = $type "
            "RETURN b.id, b.name, b.description, r.source_refs "
            "ORDER BY r.weight DESC, b.name, b.id LIMIT $limit",
            {"ids": ids, "rels": rel_types, "type": entity_type, "limit": limit},
        )
        for entity_id, name, description, refs in result.result_set:
            out.append(
                {
                    "id": str(entity_id), "name": str(name), "type": entity_type,
                    "description": str(description or ""),
                    "chunk_ids": [
                        ref["chunk_id"] for ref in json.loads(refs or "[]") if ref.get("chunk_id")
                    ],
                }
            )
    return out
