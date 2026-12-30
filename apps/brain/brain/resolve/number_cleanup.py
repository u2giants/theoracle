"""Take unclear short numbers out of entries they joined before the rule (#768).

``set_numbers_aside`` keeps new ones out; this step applies the same rule to what
was linked earlier. Queued by hand as a ``resolve`` job:

- ``{"mode": "count_repairs", "step": "numbers"}`` only counts, and keeps the
  numbers and a sample of the facts that would go with the job;
- the same with ``"apply": true`` unlinks them, after saving each one in
  ``cmap.entity_repair``. ``"step": "undo"`` puts them back, as for every repair.

One run stops after 15 minutes; ``"after": <last_entry>`` goes on. No model is called.
"""

from __future__ import annotations

import time
from typing import Any

from psycopg.types.json import Json

from brain.corrections import Corrections, load_corrections, mention_key
from brain.db import lock_entity_writes
from brain.resolve.waiting import (
    NUMBER_DIGITS,
    NUMBER_TYPES,
    SOURCE_SHARED,
    is_short_number,
    unclear_numbers,
)

SAMPLE = 20
# The kinds of rows this step saves; ``row_key`` holds the mention's id.
MENTION, NAME = "number_mention", "number_name"


def _entries(conn: Any, corrections: Corrections, after: str) -> dict[str, list[str]]:
    """Entry id → its short numbers, as linking recorded them, in order of id."""
    found: dict[str, list[str]] = {}
    for entity_id, etype, name in conn.execute(
        "SELECT entity_id::text, entity_type, normalized_name FROM cmap.entity_alias "
        "WHERE entity_type = ANY(%s) AND source = 'resolve' "
        "AND normalized_name ~ '^[0-9][0-9 ]*$' "
        "AND length(replace(normalized_name, ' ', '')) <= %s ORDER BY entity_id::text",
        (list(NUMBER_TYPES), NUMBER_DIGITS),
    ).fetchall():
        key = mention_key(name, etype)
        decided = corrections.merge_partners(key) or corrections.has_blocking_pair(key)
        if entity_id > after and not decided:
            found.setdefault(entity_id, []).append(name)
    conn.commit()
    return found


def _unclear(conn: Any, entity_id: str, names: list[str]) -> list[str]:
    rows = conn.execute(
        "SELECT id::text, entity_type, surface_name, description FROM cmap.mention "
        "WHERE entity_id = %s AND normalized_name = ANY(%s)",
        (entity_id, names),
    ).fetchall()
    conn.commit()
    return sorted(unclear_numbers([(row[0], row[1], row[2], row[3]) for row in rows]))


_FACTS = (
    "SELECT r.id::text, r.description FROM cmap.relation r JOIN cmap.chunk c ON c.id = r.chunk_id "
    "JOIN cmap.source s ON s.id = c.source_id "
    "WHERE (r.from_mention_id = ANY(%s::uuid[]) OR r.to_mention_id = ANY(%s::uuid[])) "
    f"AND r.valid_to IS NULL AND r.retracted_at IS NULL AND {SOURCE_SHARED}"
)


def _unlink(conn: Any, job_id: str, entity_id: str, mentions: list[str]) -> int:
    """Save and unlink the mentions of one entry, in one transaction."""
    from brain.resolve.repair_write import _close_if_empty, _forget_description
    from brain.resolve.resolve import mark_for_recount

    lock_entity_writes(conn)
    done = conn.execute(
        "WITH gone AS (UPDATE cmap.mention SET entity_id = NULL, waits_since = now() "
        "WHERE id = ANY(%s::uuid[]) AND entity_id = %s RETURNING id) "
        "INSERT INTO cmap.entity_repair (job_id, table_name, row_key, from_id, to_id) "
        "SELECT %s, %s, jsonb_build_object('id', id), %s, %s FROM gone",
        (mentions, entity_id, job_id, MENTION, entity_id, entity_id),
    ).rowcount
    shown = conn.execute(
        "SELECT e.entity_type, e.canonical_name, (SELECT m.surface_name FROM cmap.mention m "
        "JOIN cmap.chunk c ON c.id = m.chunk_id JOIN cmap.source s ON s.id = c.source_id "
        f"WHERE m.entity_id = e.id AND {SOURCE_SHARED} GROUP BY m.surface_name ORDER BY count(*) DESC, "
        "m.surface_name LIMIT 1) FROM cmap.entity e WHERE e.id = %s",
        (entity_id,),
    ).fetchone()
    # An order must not go on being shown as the price that left: "$12.64", 1264.
    if shown and shown[2] and shown[1] != shown[2] and is_short_number(shown[0], shown[1]):
        conn.execute(
            "INSERT INTO cmap.entity_repair (job_id, table_name, from_id, to_id, old_row) "
            "VALUES (%s, %s, %s, %s, %s)",
            (job_id, NAME, entity_id, entity_id, Json({"old": shown[1], "new": shown[2]})),
        )
        conn.execute(
            "UPDATE cmap.entity SET canonical_name = %s WHERE id = %s", (shown[2], entity_id)
        )
    _forget_description(conn, entity_id)
    _close_if_empty(conn, entity_id)
    mark_for_recount(conn, {entity_id})
    conn.commit()
    return done


def clean_numbers(conn: Any, job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Count what would be unlinked; with ``apply`` also do it."""
    from brain.resolve.repair import MAX_SECONDS

    apply = payload.get("apply") is True
    deadline = time.monotonic() + MAX_SECONDS
    last = str(payload.get("after") or "")
    entries = _entries(conn, load_corrections(conn), last)
    changed = mentions = emptied = checked = 0
    facts: dict[str, str] = {}  # by id: one fact can join two of the entries
    for entity_id, names in entries.items():
        if time.monotonic() > deadline:
            break
        unclear = _unclear(conn, entity_id, names)
        if unclear:
            changed += 1
            facts.update(conn.execute(_FACTS, (unclear, unclear)).fetchall())
            emptied += not conn.execute(
                "SELECT EXISTS (SELECT 1 FROM cmap.mention WHERE entity_id = %s "
                "AND id <> ALL(%s::uuid[]))",
                (entity_id, unclear),
            ).fetchone()[0]
            conn.commit()
            mentions += _unlink(conn, job_id, entity_id, unclear) if apply else len(unclear)
        checked += 1
        last = entity_id
    # Ids are random, so the first ones are a fair sample, the same on every run.
    sample = [facts[fact_id] for fact_id in sorted(facts)[:SAMPLE]]
    return {
        "applied": apply, "entries": changed, "mentions": mentions, "facts": len(facts),
        "entries_left_empty": emptied, "facts_sample": sample,
        "last_entry": last, "entries_not_checked": len(entries) - checked,
    }


def put_numbers_back(conn: Any, of: str) -> int:
    """Link again what job ``of`` unlinked, unless it was linked elsewhere since."""
    from brain.resolve.repair_write import _forget_description
    from brain.resolve.resolve import mark_for_recount

    back = 0
    for (entity_id,) in conn.execute(
        "SELECT DISTINCT from_id::text FROM cmap.entity_repair "
        "WHERE job_id = %s AND table_name = %s",
        (of, MENTION),
    ).fetchall():
        lock_entity_writes(conn)
        back += conn.execute(
            "UPDATE cmap.mention m SET entity_id = l.from_id, waits_since = NULL "
            "FROM cmap.entity_repair l WHERE l.job_id = %s AND l.table_name = %s "
            "AND l.from_id = %s AND m.id = (l.row_key->>'id')::uuid AND m.entity_id IS NULL "
            "AND EXISTS (SELECT 1 FROM cmap.entity e WHERE e.id = l.from_id)",
            (of, MENTION, entity_id),
        ).rowcount
        # A name changed since then, by a person or the describer, stays.
        conn.execute(
            "UPDATE cmap.entity e SET canonical_name = l.old_row->>'old' "
            "FROM cmap.entity_repair l WHERE l.job_id = %s AND l.table_name = %s "
            "AND l.from_id = %s AND e.id = l.from_id AND e.canonical_name = l.old_row->>'new'",
            (of, NAME, entity_id),
        )
        _forget_description(conn, entity_id)
        # An entry left empty was closed for descriptions; it has mentions again.
        conn.execute(
            "UPDATE cmap.entity SET described_at_count = COALESCE(described_at_count, 0) "
            "WHERE id = %s",
            (entity_id,),
        )
        mark_for_recount(conn, {entity_id})
        conn.execute(
            "DELETE FROM cmap.entity_repair WHERE job_id = %s AND from_id = %s "
            "AND table_name IN (%s, %s)",
            (of, entity_id, MENTION, NAME),
        )
        conn.commit()
    conn.commit()
    return back
