"""The facts of an old copy go to the conversation that covers it (#520).

Two readings of the same text find different facts, so withdrawing a copy whose
every message stands elsewhere could still take a fact off the Map. Each fact the
other conversation lacks is written there first, in the passage that holds its
quote. What was written is kept in the copy's own row, so ``bring_back`` can undo it.
"""

from __future__ import annotations

from typing import Any

from brain.db import insert_job
from brain.extract.relations import find_quote
from brain.intake.retract import _queue_project, lock_intake_source_changes
from brain.resolve.bitemporal import sync_relation_retraction

NOTE = "facts_moved"  # in cmap.source.read_notes of the withdrawn copy

_FACTS_SQL = (  # the two names as brain.versions compares them
    "SELECT r.id::text, r.quote, r.from_mention_id::text, r.to_mention_id::text, "
    "COALESCE(f.entity_id::text, f.normalized_name || '|' || f.entity_type), r.rel_type, "
    "COALESCE(t.entity_id::text, t.normalized_name || '|' || t.entity_type) "
    "FROM cmap.chunk c JOIN cmap.relation r ON r.chunk_id = c.id "
    "JOIN cmap.mention f ON f.id = r.from_mention_id "
    "JOIN cmap.mention t ON t.id = r.to_mention_id "
    "WHERE c.source_id = %s AND r.retracted_at IS NULL ORDER BY c.ordinal, r.id"
)
_PASSAGES_SQL = (
    "SELECT c.id::text, c.text FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
    "WHERE s.id = %s AND s.map_eligible AND s.read_state = 'read' ORDER BY c.ordinal"
)
_SAME_NAME_SQL = (
    "SELECT n.id::text FROM cmap.mention m JOIN cmap.mention n ON n.chunk_id = %s "
    "AND n.entity_type = m.entity_type AND n.normalized_name = m.normalized_name "
    "AND n.entity_id IS NOT DISTINCT FROM m.entity_id WHERE m.id = %s ORDER BY n.id LIMIT 1"
)
_NEW_NAME_SQL = (
    "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, "
    "description, quote, embedding, entity_id, waits_since) "
    "SELECT %s, entity_type, surface_name, normalized_name, description, %s, embedding, "
    "entity_id, waits_since FROM cmap.mention WHERE id = %s RETURNING id::text"
)
# An end date the project job worked out is worked out again for the new row.
_NEW_FACT_SQL = (
    "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, rel_type, "
    "description, stance, confidence, quote, observed_at, valid_from, valid_to) "
    "SELECT %s, %s, %s, rel_type, description, stance, confidence, quote, observed_at, "
    "valid_from, CASE WHEN expiry_managed THEN NULL ELSE valid_to END "
    "FROM cmap.relation WHERE id = %s RETURNING id::text"
)


def missing_facts(conn: Any, old: str, new: str) -> list[tuple[Any, str]] | None:
    """The copy's facts ``new`` lacks, each with the passage of ``new`` for it.

    None when the quote of one stands in no single passage there: that fact would
    be lost, so the copy must stay. A copy that is not on the Map has none to lose.
    """
    on_map = conn.execute(
        "SELECT map_eligible FROM cmap.source WHERE id = %s", (old,)
    ).fetchone()
    if on_map is None or not on_map[0]:
        return []
    known = {tuple(row[4:]) for row in conn.execute(_FACTS_SQL, (new,)).fetchall()}
    passages = conn.execute(_PASSAGES_SQL, (new,)).fetchall()
    out = []
    for fact in conn.execute(_FACTS_SQL, (old,)).fetchall():
        if tuple(fact[4:]) in known:
            continue
        # One passage at a time: a quote running over two of them has no home.
        home = next((p[0] for p in passages if find_quote([p], fact[1])), None)
        if home is None:
            return None
        known.add(tuple(fact[4:]))
        out.append((fact, home))
    return out


def move_facts(conn: Any, facts: list[tuple[Any, str]]) -> dict[str, Any]:
    """Write ``missing_facts`` into the other conversation; the note for ``bring_back``.

    For the transaction that withdraws the copy: until then the fact has two sources.
    """
    names: list[str] = []
    written: list[str] = []

    def name(mention_id: str, passage: str, quote: str) -> str:
        there = conn.execute(_SAME_NAME_SQL, (passage, mention_id)).fetchone()
        if there:
            return there[0]
        text, own = conn.execute(
            "SELECT c.text, m.quote FROM cmap.chunk c, cmap.mention m "
            "WHERE c.id = %s AND m.id = %s",
            (passage, mention_id),
        ).fetchone()
        kept = own if find_quote([(passage, text)], own) else quote
        names.append(
            conn.execute(_NEW_NAME_SQL, (passage, kept, mention_id)).fetchone()[0]
        )
        return names[-1]

    for (fact_id, quote, first, second, *_), passage in facts:
        ends = (name(first, passage, quote), name(second, passage, quote))
        written.append(
            conn.execute(_NEW_FACT_SQL, (passage, *ends, fact_id)).fetchone()[0]
        )
    return {"facts": written, "names": names}


def bring_back(conn: Any, source_id: str) -> str:
    """Undo the withdrawal of a covered copy; reuse its original passages. The caller commits.

    Only with the note every such withdrawal leaves: a version replaced by one without
    its private lines has ``replaced_by`` too, and must never open again.
    """
    lock_intake_source_changes(conn)
    row = conn.execute(
        "SELECT read_notes->%s::text FROM cmap.source WHERE id = %s "
        "AND retracted_at IS NOT NULL AND replaced_by IS NOT NULL FOR UPDATE",
        (NOTE, source_id),
    ).fetchone()
    if row is None:
        return "not_withdrawn"
    note = row[0]
    if note is None:
        return "not_a_covered_copy"
    if note.get("newer_than"):  # the version record the withdrawal took away
        conn.execute(
            "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, "
            "decided_at) VALUES (%s, %s, 'intake_update', %s) ON CONFLICT DO NOTHING",
            (source_id, note["newer_than"], note["decided_at"]),
        )
    # Withdrawal kept the passages and mirrored the source retraction onto
    # their facts. Reverse that before removing the transferred copies.
    conn.execute(
        "UPDATE cmap.source SET retracted_at = NULL, replaced_by = NULL, "
        "read_notes = read_notes - %s::text WHERE id = %s",
        (NOTE, source_id),
    )
    sync_relation_retraction(conn, [source_id])
    conn.execute("DELETE FROM cmap.relation WHERE id = ANY(%s::uuid[])", (note["facts"],))
    conn.execute(  # a later reading may use the name for a fact of its own
        "DELETE FROM cmap.mention m WHERE m.id = ANY(%s::uuid[]) AND NOT EXISTS ("
        "SELECT 1 FROM cmap.relation r WHERE r.from_mention_id = m.id) AND NOT EXISTS ("
        "SELECT 1 FROM cmap.relation r WHERE r.to_mention_id = m.id)",
        (note["names"],),
    )
    # A full reread would cascade-delete those facts. Only the passage
    # vectors were cleared, so rebuild them without running extraction.
    insert_job(conn, "reembed", {"missing_only": True, "source_id": source_id})
    _queue_project(conn, {"restored_source_id": source_id})
    return "brought_back"
