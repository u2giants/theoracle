"""Which unlinked mentions are due for linking, and which rare names wait (#768).

On 2026-12-25 628,000 names were new to the map. 64% occurred once, nearly all in
email: bare numbers, dates, half sentences. Most cost a model call, and the
134,000 names seen three times or more hold 71% of the mentions. So a name seen
once or twice, only in email, waits: ``cmap.mention.waits_since`` is set, and the
mention stays stored and unlinked. Passage search does not read mentions, so a
question still finds the text. It is linked once its name is known:

* a third mention, or one outside email, is not marked and is linked as usual;
* the next run then links the waiting ones by name (``_link_waiting_names``).

"No mention is unlinked" therefore never holds: ask ``MENTION_DUE`` instead.
"""

from __future__ import annotations

from typing import Any

from brain.db import get_pool

# Conditions on ``cmap.mention m``; one of them holds for every unlinked mention.
MENTION_DUE = "m.entity_id IS NULL AND m.waits_since IS NULL"
MENTION_WAITS = "m.entity_id IS NULL AND m.waits_since IS NOT NULL"

# Condition on ``cmap.source s``. Names in a source that is withdrawn, quarantined
# or closed to everyone (a private paper) are not linked and do not count as seen:
# an entity is shown to all staff. The mention stays, so it is due again once the
# source is open.
SOURCE_OPEN = (
    "s.retracted_at IS NULL AND (s.visibility_scope = 'workspace' OR "
    "(s.visibility_scope = 'restricted' AND cardinality(s.allowed_employee_ids) > 0))"
)

RARE_BELOW = 3
# A customer mentioned once still matters.
NEVER_WAIT_TYPES = ("Person", "Customer", "Vendor", "Licensor")
_INDEXES = ("mention_due_chunk_idx", "mention_waiting_name_idx")


def names_are_due(conn: Any, source_id: str | None = None) -> bool:
    """Whether any mention (of one source) can still be linked."""
    only, params = (" AND s.id = %s::uuid", (source_id,)) if source_id else ("", ())
    row = conn.execute(
        "SELECT 1 FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id "
        "JOIN cmap.source s ON s.id = c.source_id "
        f"WHERE {MENTION_DUE} AND {SOURCE_OPEN}{only} LIMIT 1",
        params,
    ).fetchone()
    return row is not None


def rare_names_may_wait() -> bool:
    """False until the indexes that find due and waiting mentions are built."""
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT count(*) FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE i.indrelid = 'cmap.mention'::regclass AND i.indisvalid "
            "AND c.relname = ANY(%s)",
            (list(_INDEXES),),
        ).fetchone()
    return row is not None and int(row[0]) == len(_INDEXES)


def set_rare_aside(mentions: list[tuple[str, str, str]]) -> set[str]:
    """Let the rare ones among (id, type, name) wait; return their ids.

    Email includes the files attached to it (``origin = 'email'``).
    """
    asked = [m for m in mentions if m[2] and m[1] not in NEVER_WAIT_TYPES]
    if not asked or not rare_names_may_wait():
        return set()
    names = sorted({(etype, name) for _, etype, name in asked})
    with get_pool().connection() as conn:
        rare = {
            (str(etype), str(name))
            for etype, name in conn.execute(
                "SELECT q.entity_type, q.name "
                "FROM unnest(%s::text[], %s::text[]) AS q(entity_type, name) "
                "CROSS JOIN LATERAL ("
                "  SELECT count(*) AS n, "
                "  bool_or(x.origin IS DISTINCT FROM 'email') AS elsewhere FROM ("
                "    SELECT s.origin FROM cmap.mention m "
                "    JOIN cmap.chunk c ON c.id = m.chunk_id "
                "    JOIN cmap.source s ON s.id = c.source_id "
                "    WHERE m.entity_type = q.entity_type "
                f"    AND m.normalized_name = q.name AND {SOURCE_OPEN} LIMIT %s) x"
                ") seen WHERE seen.n < %s AND NOT COALESCE(seen.elsewhere, false)",
                ([t for t, _ in names], [n for _, n in names], RARE_BELOW, RARE_BELOW),
            ).fetchall()
        }
        ids = [mid for mid, etype, name in asked if (etype, name) in rare]
        marked = conn.execute(
            "UPDATE cmap.mention m SET waits_since = now() "
            f"WHERE m.id = ANY(%s::uuid[]) AND {MENTION_DUE} RETURNING m.id::text",
            (ids,),
        ).fetchall()
        conn.commit()
    return {str(row[0]) for row in marked}


def waiting_count() -> int:
    """How many mentions wait, for the health page."""
    if not rare_names_may_wait():
        return 0
    with get_pool().connection() as conn:
        row = conn.execute(
            f"SELECT count(*) FROM cmap.mention m WHERE {MENTION_WAITS}"
        ).fetchone()
    return int(row[0]) if row is not None else 0
