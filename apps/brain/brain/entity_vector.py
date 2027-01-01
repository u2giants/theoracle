"""A narrow half-precision copy of the entity vectors (#1920).

``brain/sql/158`` keeps it current with a trigger; ``run_backfill`` fills it
once for the entities that were already there. Readers use it only once
``ready``: until then they score ``cmap.entity`` as before.

``brain/sql/161`` keeps each vector's signature (the sign of each number) from
this copy. ``signature_batch`` fills it once, after the copy is complete.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any

import psycopg

from brain.config import get_settings
from brain.db import get_pool

logger = logging.getLogger(__name__)

# Small: a writer of one of these entities waits until the batch commits.
BACKFILL_BATCH = 500
SIGNATURE_BATCH = 2000  # locks no entity
BACKFILL_REST_S = 0.2
BACKFILL_WAIT_S = 30.0  # after a failed batch, and while draining
_START = "00000000-0000-0000-0000-000000000000"

# Never waits for a row another transaction holds, so it cannot deadlock with a
# writer; a row passed over here is found by the checking pass.
_FILL_SQL = """
WITH b AS MATERIALIZED (
  SELECT id, embedding FROM cmap.entity WHERE id > %(after)s
  ORDER BY id LIMIT %(size)s FOR SHARE SKIP LOCKED
), gone AS (
  DELETE FROM cmap.entity_vector v USING b
  WHERE v.entity_id = b.id AND b.embedding IS NULL
), kept AS (
  INSERT INTO cmap.entity_vector AS v (entity_id, embedding)
  SELECT id, embedding::halfvec(1024) FROM b WHERE embedding IS NOT NULL ORDER BY id
  ON CONFLICT (entity_id) DO UPDATE SET embedding = excluded.embedding
  WHERE v.embedding IS DISTINCT FROM excluded.embedding
)
SELECT count(*), (SELECT id FROM b ORDER BY id DESC LIMIT 1) FROM b
"""

# Missing, outdated and left-over copies in the next range, locking nothing.
_CHECK_SQL = """
WITH b AS MATERIALIZED (
  SELECT id, embedding FROM cmap.entity WHERE id > %(after)s ORDER BY id LIMIT %(size)s
)
SELECT count(*), (SELECT id FROM b ORDER BY id DESC LIMIT 1),
       count(*) FILTER (WHERE b.embedding::halfvec(1024) IS DISTINCT FROM v.embedding)
FROM b LEFT JOIN cmap.entity_vector v ON v.entity_id = b.id
"""


def _one_row(
    conn: psycopg.Connection, sql: str, params: dict[str, Any] | None = None
) -> tuple[Any, ...]:
    row = conn.execute(sql, params).fetchone()
    if row is None:  # the state row is inserted by brain/sql/158
        raise RuntimeError("cmap.entity_vector_backfill has no row")
    return row


def backfill_batch(conn: psycopg.Connection, size: int = BACKFILL_BATCH) -> bool:
    """Fill or check the next ``size`` entities and commit; True once complete.

    Complete means a whole checking pass found no missing or outdated copy.
    """
    conn.execute("SET LOCAL statement_timeout = '60s'")
    after, checking, wrong, done_at = _one_row(
        conn,
        "SELECT last_entity, checking, wrong, done_at "
        "FROM cmap.entity_vector_backfill FOR UPDATE",
    )
    if done_at is not None:
        conn.commit()
        return True
    params = {"after": after, "size": size}
    if checking:
        count, last, found = _one_row(conn, _CHECK_SQL, params)
        if found:
            conn.execute(_FILL_SQL, params)
        wrong += found
    else:
        count, last = _one_row(conn, _FILL_SQL, params)
    done = False
    if count < size:  # the end of a pass
        done = checking and wrong == 0
        if checking and wrong:
            logger.info("entity vector copy: %d rows to fix, checking again", wrong)
        checking, wrong, last = True, 0, _START
    conn.execute(
        "UPDATE cmap.entity_vector_backfill SET last_entity = COALESCE(%s, last_entity), "
        "checking = %s, wrong = %s, done_at = CASE WHEN %s THEN now() END",
        (last, checking, wrong, done),
    )
    conn.commit()
    return done


_SIGNATURE_SQL = """
WITH b AS MATERIALIZED (
  SELECT entity_id, embedding FROM cmap.entity_vector WHERE entity_id > %(after)s
  ORDER BY entity_id LIMIT %(size)s
), kept AS (
  INSERT INTO cmap.entity_signature (entity_id, bits)
  SELECT entity_id, binary_quantize(embedding)::bit(1024) FROM b
  ON CONFLICT (entity_id) DO NOTHING
)
SELECT count(*), (SELECT entity_id FROM b ORDER BY entity_id DESC LIMIT 1) FROM b
"""


def signature_batch(conn: psycopg.Connection, size: int = SIGNATURE_BATCH) -> bool:
    """Sign the next ``size`` copies and commit; True once every one is signed.

    A write that lands meanwhile wins: its trigger replaces the signature, and
    this never overwrites one.
    """
    conn.execute("SET LOCAL statement_timeout = '60s'")
    # A writer that signed the same entities must never be the one aborted:
    # give up before the deadlock check (1 s) and try the batch again later.
    conn.execute("SET LOCAL lock_timeout = '200ms'")
    after, done_at = _one_row(
        conn,
        "SELECT last_entity, done_at FROM cmap.entity_signature_backfill FOR UPDATE",
    )
    if done_at is not None:
        conn.commit()
        return True
    count, last = _one_row(conn, _SIGNATURE_SQL, {"after": after, "size": size})
    done = count < size
    conn.execute(
        "UPDATE cmap.entity_signature_backfill SET "
        "last_entity = COALESCE(%s, last_entity), "
        "done_at = CASE WHEN %s THEN now() END",
        (last, done),
    )
    conn.commit()
    return done


def _table_exists(conn: Any, qualified_name: str) -> bool:
    row = conn.execute("SELECT to_regclass(%s)", (qualified_name,)).fetchone()
    return row is not None and row[0] is not None


def signatures_ready(conn: Any) -> bool:
    """True once every entity with a vector has its signature."""
    if not _table_exists(conn, "cmap.entity_signature_backfill"):
        return False
    return (
        conn.execute(
            "SELECT 1 FROM cmap.entity_signature_backfill WHERE done_at IS NOT NULL"
        ).fetchone()
        is not None
    )


def keep_signatures_cached(conn: Any) -> None:
    """Read the signatures so they stay in the database's memory (#1920).

    The filter makes it read the table itself rather than its key index.
    """
    if not _table_exists(conn, "cmap.entity_signature"):
        return
    conn.execute("SELECT count(*) FROM cmap.entity_signature WHERE bit_count(bits) >= 0")


def run_backfill(stop: threading.Event, should_pause: Callable[[], bool]) -> None:
    """Fill the copy, then its signatures, then end; ``should_pause`` holds it.

    The position is saved so a legacy backfill can resume after a restart.
    """
    if get_settings().brain_legacy_graphrag_frozen:
        return
    while not stop.is_set():
        try:
            if should_pause():
                stop.wait(BACKFILL_WAIT_S)
                continue
            with get_pool().connection() as conn:
                if not _table_exists(conn, "cmap.entity_vector_backfill"):
                    logger.info("entity vector backfill table is absent, ending fill")
                    return
                if not ready(conn):
                    table, step = "entity_vector", backfill_batch
                elif not signatures_ready(conn):
                    table, step = "entity_signature", signature_batch
                else:
                    return
                done = step(conn)
            if done:
                with get_pool().connection() as conn:
                    conn.execute(f"ANALYZE cmap.{table}")
                    conn.commit()
                logger.info("%s fill complete", table)
        except Exception:  # noqa: BLE001 - the position is saved; try again
            logger.warning("entity vector fill batch failed", exc_info=True)
            stop.wait(BACKFILL_WAIT_S)
            continue
        stop.wait(BACKFILL_REST_S)


def ready(conn: Any) -> bool:
    """True once every entity with a vector has its copy."""
    if not _table_exists(conn, "cmap.entity_vector_backfill"):
        return False
    return (
        conn.execute(
            "SELECT 1 FROM cmap.entity_vector_backfill WHERE done_at IS NOT NULL"
        ).fetchone()
        is not None
    )
