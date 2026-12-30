"""Count the names an earlier full reading left in rows today's table rule skips (#2586).

``tables.plan_table`` decides which passages of a long sheet a model reads. Files read
before that rule (#1922) still hold a name for nearly every cell of the skipped passages.
This only counts; it writes nothing. What a later clean-up would keep:

- every passage and its text, so every row stays searchable;
- the names the column rule gives (items, orders, customers). ``column_names_missing`` are
  the ones it has not stored yet: that must be 0 before anything is removed;
- every mention of the same name in other passages.

Run inside the brain container, one file at a time (no query may take over 60 seconds):

    python -m brain.extract.old_table_names ID
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from collections.abc import Iterator
from typing import Any

from brain.db import get_pool
from brain.extract.normalize import normalize_name
from brain.extract.tables import COLUMN_NOTE, plan_table

PIECE = 250  # passages, or names, read together

_MENTIONS_SQL = """
SELECT m.chunk_id::text, m.entity_id::text, m.entity_type, m.normalized_name,
       starts_with(COALESCE(m.description, ''), %s)
FROM cmap.mention m WHERE m.chunk_id = ANY(%s::uuid[])
"""
_TIED_SQL = """
SELECT (SELECT count(*) FROM cmap.relation WHERE chunk_id = ANY(%(ids)s::uuid[])),
       (SELECT count(*) FROM cmap.process_event WHERE chunk_id = ANY(%(ids)s::uuid[]))
"""
# Stops counting one past what the skipped passages hold: a common name is not read in full.
_ONLY_HERE_SQL = """
SELECT e.entity_type FROM unnest(%s::uuid[], %s::int[]) h(id, n)
JOIN cmap.entity e ON e.id = h.id
WHERE (SELECT count(*) FROM (
    SELECT 1 FROM cmap.mention m WHERE m.entity_id = h.id LIMIT h.n + 1) c) <= h.n
"""


def _pieces(ids: list[str]) -> Iterator[list[str]]:
    for start in range(0, len(ids), PIECE):
        yield ids[start : start + PIECE]


def count_old_names(conn: Any, source_id: str) -> dict[str, Any]:
    """What an earlier full reading left in the skipped passages of one file."""
    started = time.monotonic()
    passages = conn.execute(
        "SELECT id::text, text, locator FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal",
        (source_id,),
    ).fetchall()
    plan = plan_table(passages)
    skipped = [passage[0] for passage in passages if passage[0] in plan.skip]
    held: Counter[str] = Counter()  # name → its old mentions in skipped passages
    types: Counter[str] = Counter()
    by_rule: set[tuple[str, str]] = set()
    for piece in _pieces([passage[0] for passage in passages]):
        for chunk_id, entity_id, kind, name, rule in conn.execute(
            _MENTIONS_SQL, (COLUMN_NOTE, piece)
        ).fetchall():
            if rule:
                by_rule.add((kind, name))
            elif chunk_id in plan.skip:
                types[kind] += 1
                held[entity_id or ""] += 1
    not_linked = held.pop("", 0)
    only_here: Counter[str] = Counter()
    for piece in _pieces(sorted(held)):
        only_here.update(
            row[0]
            for row in conn.execute(
                _ONLY_HERE_SQL, (piece, [held[entity_id] for entity_id in piece])
            ).fetchall()
        )
    relations = events = 0
    for piece in _pieces(skipped):
        tied = conn.execute(_TIED_SQL, {"ids": piece}).fetchone()
        relations, events = relations + tied[0], events + tied[1]
    decisions = conn.execute(
        "SELECT count(*), count(DISTINCT title) FROM cmap.decision_record "
        "WHERE source_id = %s AND chunk_id = ANY(%s::uuid[])",
        (source_id, skipped),
    ).fetchone()
    findings = conn.execute(
        "SELECT count(*) FROM cmap.community c "
        "CROSS JOIN LATERAL jsonb_path_query(c.findings, '$[*]') f "
        "WHERE f->'source_ids' ? %s",
        (source_id,),
    ).fetchone()[0]
    column_names = {
        (key.entity_type, normalize_name(key.name, key.entity_type)) for key in plan.keys
    }
    return {
        "source_id": source_id,
        "passages": len(passages),
        "skipped": len(skipped),
        "old_mentions": types.total(),
        "old_mentions_by_type": dict(types.most_common()),
        "not_linked_to_a_name": not_linked,
        "names": len(held),
        "names_only_here": dict(only_here.most_common()),
        "column_names": len(column_names),
        "column_names_missing": len(column_names - by_rule),
        "relations": relations,
        "process_events": events,
        "decisions": decisions[0],
        "decision_titles": decisions[1],
        # A finding names its files, not its passages, so this is for the whole file.
        "findings_of_the_file": findings,
        "seconds": round(time.monotonic() - started, 1),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source_id", metavar="ID")
    source_id = parser.parse_args().source_id
    with get_pool().connection() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        conn.execute("SET LOCAL statement_timeout = '60s'")
        found = count_old_names(conn, source_id)
        conn.rollback()
    print(json.dumps(found, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
