"""Passage search over one entry per distinct text (#1920).

Many passages are copies of each other, and the vector index stopped among the
copies and missed the closest text. Here each distinct text has one signature
(the sign of each of its 1,024 numbers) and one half-precision vector. A
question ranks all signatures exactly, re-ranks the best by vector, and then
reads the passages that hold those texts under the same filters as every other
passage search. Visibility, function scope, supersession and retraction are
read from the passage and its source at question time, never stored here.

``brain/sql/095`` keeps the tables current with a trigger;
``handle_passage_index`` fills them once for passages written before it.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

import psycopg

from brain.db import get_pool

logger = logging.getLogger(__name__)

# The fill takes a fresh connection per batch, which pauses it while a question
# is being answered (brain/questions.py).
BACKFILL_BATCH = 500
BACKFILL_REST_S = 0.2
BACKFILL_SLICE_S = 240.0

# Texts re-ranked by vector. Measured 2026-12-23 on 597,000 texts: 99.8% of
# the closest found on average and never less than 91%.
CANDIDATES = 2000
# Company-wide, the most signatures looked through for that many permitted texts.
# Looking stops as soon as there are enough.
SCANNED = 40_000

_BACKFILL_SQL = """
WITH b AS MATERIALIZED (
  SELECT id, source_id, cmap.passage_key(text) AS key, embedding
  FROM cmap.chunk WHERE id > %(after)s ORDER BY id LIMIT %(size)s FOR SHARE
), e AS (
  SELECT DISTINCT ON (key) key, embedding FROM b WHERE embedding IS NOT NULL ORDER BY key
), v AS (
  INSERT INTO cmap.passage_vector (key, embedding)
  SELECT key, l2_normalize(embedding)::halfvec(1024) FROM e ORDER BY key
  ON CONFLICT (key) DO NOTHING
), g AS (
  INSERT INTO cmap.passage_signature (key, bits)
  SELECT key, binary_quantize(embedding)::bit(1024) FROM e ORDER BY key
  ON CONFLICT (key) DO NOTHING
), m AS (
  INSERT INTO cmap.chunk_passage (chunk_id, key, source_id)
  SELECT id, key, source_id FROM b WHERE embedding IS NOT NULL
  ON CONFLICT (chunk_id) DO NOTHING
)
SELECT count(*), (SELECT id FROM b ORDER BY id DESC LIMIT 1) FROM b
"""


def backfill_batch(conn: psycopg.Connection, size: int = BACKFILL_BATCH) -> bool:
    """Fill the next ``size`` passages and commit; True once nothing is left."""
    conn.execute("SET LOCAL statement_timeout = '60s'")
    after, done_at = conn.execute(
        "SELECT last_chunk, done_at FROM cmap.passage_backfill FOR UPDATE"
    ).fetchone()
    if done_at is not None:
        conn.commit()
        return True
    count, last = conn.execute(_BACKFILL_SQL, {"after": after, "size": size}).fetchone()
    done = count < size
    conn.execute(
        "UPDATE cmap.passage_backfill SET last_chunk = COALESCE(%s, last_chunk), "
        "done_at = CASE WHEN %s THEN now() END",
        (last, done),
    )
    conn.commit()
    return done


def handle_passage_index(
    job: dict[str, Any], should_pause: Callable[[], bool] = lambda: False
) -> None:
    """Worker job ``passage_index``: fill for one time slice, then give way."""
    stop = time.monotonic() + BACKFILL_SLICE_S
    batches = 0
    while time.monotonic() < stop and not should_pause():
        with get_pool().connection() as conn:
            done = backfill_batch(conn)
        batches += 1
        if done:
            with get_pool().connection() as conn:
                conn.execute(
                    "ANALYZE cmap.passage_signature, cmap.passage_vector, cmap.chunk_passage"
                )
                conn.commit()
            break
        time.sleep(BACKFILL_REST_S)
    logger.info("passage_index %s: %d batches", job.get("id"), batches)


def maybe_queue_passage_index() -> bool:
    """Queue one ``passage_index`` while the one-time fill is not done."""
    with get_pool().connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '15s'")
        row = conn.execute(
            "INSERT INTO cmap.job (kind, payload) SELECT 'passage_index', '{}'::jsonb "
            "WHERE EXISTS (SELECT 1 FROM cmap.passage_backfill WHERE done_at IS NULL) "
            "AND NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = 'passage_index' "
            "AND (state IN ('queued', 'running') OR (state = 'failed' "
            "AND COALESCE(finished_at, created_at) > now() - interval '30 minutes'))) "
            "RETURNING id"
        ).fetchone()
        conn.commit()
    return row is not None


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
