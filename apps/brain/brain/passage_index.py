"""Passage search over one entry per distinct text (#1920).

Many passages are copies of each other, and the vector index stopped among the
copies and missed the closest text. Here each distinct text has one signature
(the sign of each of its 1,024 numbers) and one half-precision vector. A
question ranks all signatures exactly, re-ranks the best by vector, and then
reads the passages that hold those texts under the same filters as every other
passage search. Visibility, function scope, supersession and retraction are
read from the passage and its source at question time, never stored here.

``brain/sql/095`` keeps the tables current with a trigger; ``run_backfill``
fills them once for passages written before it.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

import psycopg

from brain import entity_vector
from brain.config import get_settings
from brain.db import get_pool

logger = logging.getLogger(__name__)

# The fill takes a fresh connection per batch, which pauses it while a question
# is being answered (brain/questions.py).
BACKFILL_BATCH = 500
BACKFILL_REST_S = 0.2
BACKFILL_WAIT_S = 30.0  # after a failed batch, and while draining

# Texts re-ranked by vector. Measured 2026-12-24 on 609,000 production texts,
# 44 questions company-wide: 98.5% of the closest found on average and never
# less than 84% (500 fell to 52%). 2,000 found 99.6% but read twice as much.
CANDIDATES = 1000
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


def run_backfill(stop: threading.Event, should_pause: Callable[[], bool]) -> None:
    """Fill the tables, then end; ``should_pause`` holds it during a drain.

    It has its own thread, named ``brain-*`` so each batch also waits while a
    question is answered. As a queued job it sat behind hour-long syncs before
    every slice.

    The saved position is locked while a batch runs, so two fills (old and new
    container during a release) take turns and never redo or skip passages.

    One-time code: once ``done_at`` is set, delete this, ``backfill_batch``,
    its thread in ``__main__``, the ``passage_index`` handler and their tests.
    """
    while not stop.is_set():
        try:
            if should_pause():
                stop.wait(BACKFILL_WAIT_S)
                continue
            with get_pool().connection() as conn:
                if ready(conn):
                    return
                done = backfill_batch(conn)
            if done:
                with get_pool().connection() as conn:
                    conn.execute(
                        "ANALYZE cmap.passage_signature, cmap.passage_vector, cmap.chunk_passage"
                    )
                    conn.commit()
                logger.info("passage index fill finished")
                return
        except Exception:  # noqa: BLE001 - the cursor is saved; try again
            logger.warning("passage index fill batch failed", exc_info=True)
            stop.wait(BACKFILL_WAIT_S)
            continue
        stop.wait(BACKFILL_REST_S)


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
        entity_vector.keep_signatures_cached(conn)


def ready(conn: Any) -> bool:
    """True once every passage is in the tables."""
    return (
        conn.execute("SELECT 1 FROM cmap.passage_backfill WHERE done_at IS NOT NULL").fetchone()
        is not None
    )


# Ordinary passages and search-only system records are searched apart: every
# search here reads one of the two.
_OPEN_TIER = "s.ingest_tier != 'rag_only'"
_RECORD_TIER = "s.ingest_tier = 'rag_only'"

# Every copy of a text, under the alias ``c`` the shared passage filters use
# (they read only ``c.id``, ``c.source_id`` and the source ``s``). One of the
# tiers above goes in the WHERE after it.
_COPIES = (
    "(SELECT chunk_id AS id, source_id, key FROM cmap.chunk_passage) c "
    "JOIN cmap.source s ON s.id = c.source_id"
)


# The same copies, reached from the named documents (one parameter). The list
# above, with the department test, reads about 500 MB however few documents are
# asked about; from the documents it reads their passages only (#1920). Up to
# FEW_PASSAGES passages that is also the faster way once both are in memory
# (0.1-0.6 s against 0.5-0.9 s), and it took 6 s at most read from disk, where
# the whole list overran the 8 s a search has. Above it the two cost the same.
#
# Each chunk looks up its own row, and the wording forces that: a lateral with
# OFFSET 0 cannot be flattened into a join. As a plain join the planner's row
# estimate decided, and it matched 250 chunks against the whole 110 MB key index,
# 6 s cold.
_COPIES_OF = (
    "(SELECT p.chunk_id AS id, p.source_id, p.key FROM cmap.chunk k "
    "CROSS JOIN LATERAL (SELECT chunk_id, source_id, key FROM cmap.chunk_passage "
    "WHERE chunk_id = k.id OFFSET 0) p "
    "WHERE k.source_id = ANY(%s::uuid[])) c "
    "JOIN cmap.source s ON s.id = c.source_id"
)
FEW_PASSAGES = 40_000


# The texts whose signatures are closest, with each one's exact distance.
_RERANK_SQL = (
    "SELECT v.key, v.embedding <=> %s::halfvec(1024) AS distance "
    "FROM picked JOIN cmap.passage_vector v USING (key) ORDER BY distance, v.key"
)
_CLOSEST_SQL = (
    "WITH picked AS MATERIALIZED (SELECT key FROM cmap.passage_signature "
    "ORDER BY bits <~> %s::bit(1024), key LIMIT %s) " + _RERANK_SQL
)


def _closest_params(vector: list[float], vec: str) -> list[Any]:
    return ["".join("1" if value > 0 else "0" for value in vector), CANDIDATES, vec]


def closest_texts(conn: Any, vector: list[float], *, vec: str, limit: int) -> list[str]:
    """The ``limit`` distinct passage texts of the whole brain nearest ``vector``.

    No permission filter: for background work that reads the whole brain.
    """
    # Deleted or replaced texts can keep their signatures. Exclude them before
    # the candidate limit, or they can crowd out every live text.
    rows = conn.execute(
        "WITH picked AS MATERIALIZED (SELECT g.key FROM cmap.passage_signature g "
        "WHERE EXISTS (SELECT 1 FROM cmap.chunk_passage cp WHERE cp.key = g.key) "
        "ORDER BY g.bits <~> %s::bit(1024), g.key LIMIT %s), "
        "ranked AS MATERIALIZED (" + _RERANK_SQL + " LIMIT %s) "
        "SELECT one.text FROM ranked r CROSS JOIN LATERAL "
        "(SELECT c.text FROM cmap.chunk_passage cp JOIN cmap.chunk c ON c.id = cp.chunk_id "
        "WHERE cp.key = r.key LIMIT 1) one ORDER BY r.distance, r.key",
        [*_closest_params(vector, vec), limit],
    ).fetchall()
    return [str(row[0]) for row in rows]


def matching(
    vector: list[float],
    *,
    vec: str,
    word_column: str,
    word_query: str,
    word_params: list[Any],
    where: str,
    where_params: list[Any],
    scoped: bool,
    limit: int,
    held: list[str] | None = None,
    listing_where: str | None = None,
    records: bool = False,
) -> tuple[str, list[Any]]:
    """One permitted passage per distinct text holding the words, nearest first.

    Only the ``CANDIDATES`` closest texts are looked at, so fewer than
    ``limit`` rows means the words must be searched for on their own. With
    ``scoped`` they are the closest among the texts ``where`` permits: a
    function may hold 1% of the texts, so the closest of all would miss it.
    ``held`` is that list when this question's ``search`` already built it; the
    passage returned is still tested against ``where``. ``listing_where`` is
    what the listing tests, as in ``search``. ``records`` looks among the
    system records instead of the ordinary passages.
    """
    tier = _RECORD_TIER if records else _OPEN_TIER
    closest, params = _CLOSEST_SQL, _closest_params(vector, vec)
    if held:
        closest = (
            "SELECT v.key, v.embedding <=> %s::halfvec(1024) AS distance "
            "FROM cmap.passage_vector v WHERE v.key = ANY(%s::uuid[]) "
            "ORDER BY distance, v.key"
        )
        params = [vec, held]
    elif scoped:
        closest = (
            f"WITH held AS MATERIALIZED (SELECT DISTINCT c.key FROM {_COPIES} WHERE {tier}"
            f"{where if listing_where is None else listing_where}), "
            "picked AS MATERIALIZED (SELECT g.key FROM cmap.passage_signature g "
            "WHERE (g.key IN (SELECT key FROM held)) IS TRUE "
            "ORDER BY g.bits <~> %s::bit(1024), g.key LIMIT %s) "
            + _RERANK_SQL
        )
        params = [*where_params, *params]
    sql = (
        "WITH ranked AS MATERIALIZED (" + closest + ") "
        "SELECT hit.id::text FROM ranked r CROSS JOIN LATERAL (SELECT c.id FROM "
        "(SELECT chunk_id AS id, source_id, key FROM cmap.chunk_passage) c "
        "JOIN cmap.source s ON s.id = c.source_id "
        "JOIN cmap.chunk ch ON ch.id = c.id "
        f"WHERE {tier}" + where + " AND c.key = r.key "
        f"AND ch.{word_column} @@ {word_query} "
        "ORDER BY (s.authority_tier = 'authoritative') DESC NULLS LAST, "
        "s.effective_date DESC NULLS LAST, c.id LIMIT 1) hit LIMIT %s"
    )
    return sql, [*params, *where_params, *word_params, limit]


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
    held: list[str] | None = None,
    listing_where: str | None = None,
    within: list[str] | None = None,
    long_listing_where: str | None = None,
    records: bool = False,
) -> tuple[list[Any], dict[str, list[dict[str, str]]]]:
    """The closest permitted passages, one per distinct text.

    ``columns``, ``where`` and ``where_params`` are the ones every passage
    search uses; ``run`` executes one statement within the question's time.
    Returns the rows and, per passage id, the other sources holding the same
    text that the person may see. With ``scoped``, ``held`` receives the closest
    permitted texts, for ``matching`` in the same question.

    ``listing_where`` is ``where`` without the tests too costly to run on every
    text a function holds (#1920). It takes no other parameters. What it lets
    through is tested against ``where`` before a passage is picked or returned.

    ``within`` names the documents ``where`` already holds a scoped search to.
    It only changes how they are reached, never what is found.

    ``long_listing_where`` replaces ``listing_where`` when those documents hold
    more than ``FEW_PASSAGES``: the same test, worded for a long list.

    ``records`` searches the system records instead of the ordinary passages.
    Pass ``scoped`` with it: the records are a small part of all texts, so the
    closest of all texts could hold few of them or none.
    """
    tier = _RECORD_TIER if records else _OPEN_TIER
    bits = "".join("1" if value > 0 else "0" for value in vector)
    if scoped:
        # A function may hold very few texts: find them all, then rank them.
        # IS TRUE keeps the test a hashed filter on one pass over the table;
        # as a join the planner looked up each held text by key (1 s of 2.2 s).
        listing = where if listing_where is None else listing_where
        few = False
        if within is not None:
            counted = run(
                "SELECT count(*) FROM (SELECT 1 FROM cmap.chunk "
                "WHERE source_id = ANY(%s::uuid[]) LIMIT %s) n",
                [within, FEW_PASSAGES + 1],
            )
            few = bool(counted) and counted[0][0] <= FEW_PASSAGES
            if not few and long_listing_where is not None:
                listing = long_listing_where
        copies, held_text, of = _COPIES + " WHERE " + tier, "(g.key IN (SELECT key FROM held)) IS TRUE", []
        if few:
            copies, of = _COPIES_OF + " WHERE " + tier, [within]
            held_text = "g.key = ANY(ARRAY(SELECT key FROM held))"
        candidates = run(
            f"WITH held AS MATERIALIZED (SELECT DISTINCT c.key FROM {copies}{listing}) "
            f"SELECT g.key FROM cmap.passage_signature g WHERE {held_text} "
            "ORDER BY g.bits <~> %s::bit(1024), g.key LIMIT %s",
            [*of, *where_params, bits, CANDIDATES],
        )
        if held is not None:
            held.extend(str(row[0]) for row in candidates)
    else:
        # No ORDER BY outside: the lateral lookup walks ``near`` in its order and
        # stops at enough, instead of checking all of it and sorting.
        candidates = run(
            "WITH near AS MATERIALIZED (SELECT key FROM cmap.passage_signature "
            "ORDER BY bits <~> %s::bit(1024), key LIMIT %s) "
            "SELECT n.key FROM near n CROSS JOIN LATERAL "
            f"(SELECT 1 FROM {_COPIES} WHERE {tier}{where} AND c.key = n.key LIMIT 1) seen "
            "LIMIT %s",
            [bits, SCANNED, *where_params, CANDIDATES],
        )
    if not candidates:
        return [], {}
    keys = [row[0] for row in candidates]
    if scoped and listing_where is not None and listing_where != where:
        # Nearest first, until enough pass the whole test; it is looked up for
        # those few texts only.
        closest = run(
            "WITH ranked AS MATERIALIZED (SELECT key, embedding <=> %s::halfvec(1024) "
            "AS distance FROM cmap.passage_vector WHERE key = ANY(%s::uuid[]) "
            "ORDER BY distance, key) "
            "SELECT r.key FROM ranked r CROSS JOIN LATERAL "
            f"(SELECT 1 FROM {_COPIES} WHERE {tier}{where} AND c.key = r.key LIMIT 1) seen "
            "LIMIT %s",
            [vec, keys, *where_params, limit + 10],
        )
    else:
        closest = run(
            "SELECT key FROM cmap.passage_vector WHERE key = ANY(%s::uuid[]) "
            "ORDER BY embedding <=> %s::halfvec(1024), key LIMIT %s",
            [keys, vec, limit + 10],
        )
    if not closest:
        return [], {}
    rows = run(
        columns
        + "WHERE c.id IN (SELECT one.id FROM unnest(%s::uuid[]) k(key) CROSS JOIN LATERAL "
        f"(SELECT c.id FROM {_COPIES} WHERE {tier}{where} AND c.key = k.key "
        "ORDER BY (s.authority_tier = 'authoritative') DESC NULLS LAST, "
        "s.effective_date DESC NULLS LAST, c.id LIMIT 1) one) "
        "AND 1 - (c.embedding <=> %s::vector) >= %s "
        "ORDER BY c.embedding <=> %s::vector LIMIT %s",
        [vec, [row[0] for row in closest], *where_params, vec, floor, vec, limit],
    )
    if not rows:
        return [], {}
    also: dict[str, list[dict[str, str]]] = {}
    # A record is shown as itself: nobody reads which others hold its text.
    if records:
        return rows, also
    for chunk_id, source_id, title in run(
        "SELECT mine.chunk_id::text, o.source_id::text, o.title FROM cmap.chunk_passage mine "
        f"CROSS JOIN LATERAL (SELECT DISTINCT c.source_id, s.title FROM {_COPIES} WHERE {tier}{where} "
        "AND c.key = mine.key AND c.source_id <> mine.source_id) o "
        "WHERE mine.chunk_id = ANY(%s::uuid[]) ORDER BY 1, 3, 2",
        [*where_params, [row[0] for row in rows]],
    ):
        also.setdefault(chunk_id, []).append({"source_id": source_id, "title": str(title)})
    return rows, also
