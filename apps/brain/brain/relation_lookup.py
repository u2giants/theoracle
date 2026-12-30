"""Shared two-sided relation lookup over ``cmap.relation`` (#2289).

An ``OR`` across two joined ``cmap.mention`` aliases forces Postgres to scan
both tables. Looking up each side separately and combining them with ``UNION``
lets Postgres use ``mention_entity_chunk_idx`` together with
``relation_from_mention_idx`` / ``relation_to_mention_idx``, while still
returning self-relations once.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


def relation_ids_touching(entity_ids: str | Sequence[str]) -> tuple[str, list[Any]]:
    """Return SQL and params yielding distinct ``cmap.relation.id`` values touching ``entity_ids``.

    Uses ``UNION`` (never ``UNION ALL``) so a self-relation whose both mentions
    point at the same entity appears once.
    """
    if isinstance(entity_ids, str):
        return (
            "SELECT r.id FROM cmap.relation r "
            "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
            "WHERE fm.entity_id = %s::uuid AND fm.entity_id IS NOT NULL "
            "UNION "
            "SELECT r.id FROM cmap.relation r "
            "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
            "WHERE tm.entity_id = %s::uuid AND tm.entity_id IS NOT NULL",
            [entity_ids, entity_ids],
        )
    ids = list(entity_ids)
    return (
        "SELECT r.id FROM cmap.relation r "
        "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
        "WHERE fm.entity_id = ANY(%s::uuid[]) AND fm.entity_id IS NOT NULL "
        "UNION "
        "SELECT r.id FROM cmap.relation r "
        "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
        "WHERE tm.entity_id = ANY(%s::uuid[]) AND tm.entity_id IS NOT NULL",
        [ids, ids],
    )
