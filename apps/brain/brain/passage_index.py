"""Passage search over one entry per distinct text (#1920).

Many passages are copies of each other, and the vector index stopped among the
copies and missed the closest text. Here each distinct text has one signature
(the sign of each of its 1,024 numbers) and one half-precision vector. A
question ranks all signatures exactly, re-ranks the best by vector, and then
reads the passages that hold those texts under the same filters as every other
passage search. Visibility, function scope, supersession and retraction are
read from the passage and its source at question time, never stored here.

``brain/sql/095`` keeps the tables current with a trigger. Passages written
before it were filled in once, on 2026-12-23.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from brain.config import get_settings
from brain.db import get_pool

# Texts re-ranked by vector. Measured 2026-12-24 on 609,000 production texts,
# 44 questions company-wide: 98.5% of the closest found on average and never
# less than 84% (500 fell to 52%). 2,000 found 99.6% but read twice as much.
CANDIDATES = 1000
# Company-wide, the most signatures looked through for that many permitted texts.
# Looking stops as soon as there are enough.
SCANNED = 40_000


def keep_signatures_cached() -> None:
    """Read the signature table so it stays in the database's memory (#1920).

    Every company-wide question ranks all of it, and background reading pushes
    it out: from disk that step took about 2 s, from memory about 0.5 s. It
    runs with the periodic schedules, so it also reloads after a restart. The
    filter makes it read the table itself rather than its key index.
    """
    if not get_settings().brain_passage_signature_search_enabled:
        return
    with get_pool().connection() as conn:
        conn.execute(
            "SELECT count(*) FROM cmap.passage_signature WHERE bit_count(bits) >= 0"
        ).fetchone()


def ready(conn: Any) -> bool:
    """True once every passage is in the tables."""
    return (
        conn.execute("SELECT 1 FROM cmap.passage_backfill WHERE done_at IS NOT NULL").fetchone()
        is not None
    )


# Every copy of a text, under the alias ``c`` the shared passage filters use
# (they read only ``c.id``, ``c.source_id`` and the source ``s``).
_COPIES = (
    "(SELECT chunk_id AS id, source_id, key FROM cmap.chunk_passage) c "
    "JOIN cmap.source s ON s.id = c.source_id WHERE s.ingest_tier != 'rag_only'"
)


def search(
    run: Callable[[str, list[Any]], list[Any]],
    vector: list[float],
    *,
    vec: str,
    columns: str,
    where: str,
    where_params: list[Any],
    scoped: bool,
    floor: float,
    limit: int,
) -> tuple[list[Any], dict[str, list[dict[str, str]]]]:
    """The closest permitted passages, one per distinct text.

    ``columns``, ``where`` and ``where_params`` are the ones every passage
    search uses; ``run`` executes one statement within the question's time.
    Returns the rows and, per passage id, the other sources holding the same
    text that the person may see.
    """
    bits = "".join("1" if value > 0 else "0" for value in vector)
    if scoped:
        # A function may hold very few texts: find them all, then rank them.
        # IS TRUE keeps the test a hashed filter on one pass over the table;
        # as a join the planner looked up each held text by key (1 s of 2.2 s).
        candidates = run(
            f"WITH held AS MATERIALIZED (SELECT DISTINCT c.key FROM {_COPIES}{where}) "
            "SELECT g.key FROM cmap.passage_signature g "
            "WHERE (g.key IN (SELECT key FROM held)) IS TRUE "
            "ORDER BY g.bits <~> %s::bit(1024), g.key LIMIT %s",
            [*where_params, bits, CANDIDATES],
        )
    else:
        # No ORDER BY outside: the lateral lookup walks ``near`` in its order and
        # stops at enough, instead of checking all of it and sorting.
        candidates = run(
            "WITH near AS MATERIALIZED (SELECT key FROM cmap.passage_signature "
            "ORDER BY bits <~> %s::bit(1024), key LIMIT %s) "
            "SELECT n.key FROM near n CROSS JOIN LATERAL "
            f"(SELECT 1 FROM {_COPIES}{where} AND c.key = n.key LIMIT 1) seen "
            "LIMIT %s",
            [bits, SCANNED, *where_params, CANDIDATES],
        )
    if not candidates:
        return [], {}
    closest = run(
        "SELECT key FROM cmap.passage_vector WHERE key = ANY(%s::uuid[]) "
        "ORDER BY embedding <=> %s::halfvec(1024), key LIMIT %s",
        [[row[0] for row in candidates], vec, limit + 10],
    )
    if not closest:
        return [], {}
    rows = run(
        columns
        + "WHERE c.id IN (SELECT one.id FROM unnest(%s::uuid[]) k(key) CROSS JOIN LATERAL "
        f"(SELECT c.id FROM {_COPIES}{where} AND c.key = k.key "
        "ORDER BY (s.authority_tier = 'authoritative') DESC NULLS LAST, "
        "s.effective_date DESC NULLS LAST, c.id LIMIT 1) one) "
        "AND 1 - (c.embedding <=> %s::vector) >= %s "
        "ORDER BY c.embedding <=> %s::vector LIMIT %s",
        [vec, [row[0] for row in closest], *where_params, vec, floor, vec, limit],
    )
    if not rows:
        return [], {}
    also: dict[str, list[dict[str, str]]] = {}
    for chunk_id, source_id, title in run(
        "SELECT mine.chunk_id::text, o.source_id::text, o.title FROM cmap.chunk_passage mine "
        f"CROSS JOIN LATERAL (SELECT DISTINCT c.source_id, s.title FROM {_COPIES}{where} "
        "AND c.key = mine.key AND c.source_id <> mine.source_id) o "
        "WHERE mine.chunk_id = ANY(%s::uuid[]) ORDER BY 1, 3, 2",
        [*where_params, [row[0] for row in rows]],
    ):
        also.setdefault(chunk_id, []).append({"source_id": source_id, "title": str(title)})
    return rows, also
