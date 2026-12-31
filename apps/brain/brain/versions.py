"""Source supersession (repair plan D2).

One source can be a newer version of another. ``cmap.source_version`` records
that link (``source_id`` is the newer document, ``supersedes_source_id`` the
older one); a row with ``decided_at IS NULL`` is a pending proposal awaiting
the one-click confirm on the sources page.

Detection runs at upload (``detect_title``): same normalised title key, or —
once the first chunks are embedded during ``read_source`` — mean-pooled
embedding similarity of the first 3 chunks >= ``SIMILARITY_THRESHOLD`` with a
different content hash. Auto-accept only when the title key matches AND the
new source's ``effective_date`` is strictly later (and the title is specific
enough — ``AUTO_ACCEPT_MIN_TITLE_TOKENS``); everything else is a proposal.

``cmap.relation.status`` is COMPUTED, never hand-set: ``recompute_relation_status``
marks a relation ``superseded`` when every source supporting its fact is
superseded, else ``current``. The DB trigger added in ``sql/028`` rejects any
hand-set UPDATE. Mentions carry no column: the same rule is applied at query
time (a mention is history-only when every mention of its entity sits in a
superseded source).

Supersession never blocks ingestion or reading; detection failures are logged
and the upload continues.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from typing import Any

from brain.db import bulk_read
from brain.text_util import fold_key

logger = logging.getLogger(__name__)

# Tuned thresholds (D2): see the PR body for the rationale.
SIMILARITY_THRESHOLD = 0.9
SIMILARITY_FIRST_CHUNKS = 3
# Auto-accept needs a specific title: one-word titles ("Transcript", "Handbook")
# collide across unrelated documents and must go to the one-click confirm.
AUTO_ACCEPT_MIN_TITLE_TOKENS = 2

ORIGIN_AUTO_TITLE = "auto_title"
ORIGIN_AUTO_SIMILARITY = "auto_similarity"
ORIGIN_ADMIN = "admin"

_TITLE_EXTENSIONS = frozenset(
    {
        "pdf",
        "docx",
        "xlsx",
        "pptx",
        "txt",
        "text",
        "md",
        "csv",
        "tsv",
        "png",
        "jpg",
        "jpeg",
        "svg",
        "json",
        "vtt",
        "doc",
        "xls",
        "ppt",
    }
)
_EXT_RE = re.compile(r"\.([A-Za-z0-9]{1,5})$")


def title_key(title: str) -> str:
    """Normalised title key: drop a known file extension, then ``fold_key``.

    G1's content-key style: "Widget Policy.pdf" and "WIDGET POLICY" both fold
    to ``widget policy``. Unknown dotted suffixes are kept ("Q3.report" is a
    title, not a file name).
    """
    text = (title or "").strip()
    match = _EXT_RE.search(text)
    if match and match.group(1).casefold() in _TITLE_EXTENSIONS:
        text = text[: match.start()]
    return fold_key(text)


def superseded_source_ids(conn: Any) -> set[str]:
    """Ids of every source a decided supersession replaces (the older ones)."""
    rows = conn.execute(
        "SELECT supersedes_source_id::text FROM cmap.source_version "
        "WHERE decided_at IS NOT NULL"
    ).fetchall()
    return {str(row[0]) for row in rows}


# Why a conversation's version was left unread. ``chain._heal_sources`` reads it after
# all once nothing newer stands in its place any more.
REPLACED = "skipped:replaced"
# A newer version of the same conversation (``s``) holds its text and is, or will be,
# read. One that is closed, withdrawn, failed or kept off the Map does not count.
REPLACED_SQL = (
    "(EXISTS (SELECT 1 FROM cmap.source_version sv JOIN cmap.source n ON n.id = sv.source_id "
    "WHERE sv.supersedes_source_id = s.id AND sv.origin = 'intake_update' "
    "AND sv.decided_at IS NOT NULL AND n.retracted_at IS NULL "
    "AND n.visibility_scope = 'workspace' AND (n.map_eligible OR NOT s.map_eligible) "
    "AND n.read_state <> 'failed' "
    f"AND (n.read_state <> 'skipped' OR n.read_error = '{REPLACED}')))"
)
# Equal text is stored once, so another conversation can still use a version that one
# replaced. It stays while any conversation with messages uses it (#3209), unless the
# newer version is a cut of its private lines and it was never cut itself.
_STILL_USED = (
    "((o.private_cut OR NOT n.private_cut) AND EXISTS (SELECT 1 FROM cmap.intake_thread t "
    "JOIN cmap.intake_item i ON i.origin = t.origin AND i.thread_key = t.thread_key "
    "WHERE t.source_id = v.supersedes_source_id "
    "AND i.retracted_at IS NULL AND i.drop_reason IS NULL))"
)


def settle_replaced(conn: Any, older: list[str] | None = None) -> None:
    """Bring ``decided_at`` of the conversations' version links up to date.

    Every reader takes a version as replaced only by a link with ``decided_at``. A link
    without it still tells which version came before, which withdrawals follow.
    """
    conn.execute(
        "UPDATE cmap.source_version sv SET decided_at = CASE WHEN x.used THEN NULL ELSE now() END "
        f"FROM (SELECT v.source_id, v.supersedes_source_id, {_STILL_USED} AS used "
        "FROM cmap.source_version v JOIN cmap.source n ON n.id = v.source_id "
        "JOIN cmap.source o ON o.id = v.supersedes_source_id "
        "WHERE v.origin = 'intake_update' "
        "AND (%(older)s::uuid[] IS NULL OR v.supersedes_source_id = ANY(%(older)s::uuid[]))) x "
        "WHERE sv.source_id = x.source_id AND sv.supersedes_source_id = x.supersedes_source_id "
        "AND x.used = (sv.decided_at IS NOT NULL)",
        {"older": older},
    )


def skip_if_replaced(source_id: str) -> bool:
    """Whether to spend nothing on this version, because a newer one took its place."""
    from brain.db import get_pool  # noqa: PLC0415

    with get_pool().connection() as conn:
        if not conn.execute(
            f"SELECT 1 FROM cmap.source s WHERE s.id = %s AND {REPLACED_SQL}", (source_id,)
        ).fetchone():
            return False
        conn.execute(
            "UPDATE cmap.source SET read_state = 'skipped', read_error = %s "
            "WHERE id = %s AND read_state IN ('queued', 'reading', 'extracting')",
            (REPLACED, source_id),
        )
        conn.commit()
    return True


def _vector(text: str) -> list[float]:
    """Parse a pgvector ``::text`` value back into floats."""
    return [float(part) for part in text.strip("[]").split(",") if part]


def _mean(vectors: list[list[float]]) -> list[float]:
    size = len(vectors[0])
    total = [0.0] * size
    for vector in vectors:
        for index, value in enumerate(vector):
            total[index] += value
    return [value / len(vectors) for value in total]


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(y * y for y in b) ** 0.5
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def _first_chunk_means(conn: Any) -> dict[str, list[float]]:
    """Mean-pooled embedding of each uploaded source's first ``SIMILARITY_FIRST_CHUNKS`` chunks.

    Message-intake sources (``origin IS NOT NULL``) are excluded: they version
    deterministically by ``thread_key`` and would otherwise bloat every document
    similarity scan with thousands of thread embeddings.
    """
    rows = conn.execute(
        "SELECT source_id::text, embedding::text FROM ("
        "  SELECT c.source_id, c.embedding, "
        "    row_number() OVER (PARTITION BY c.source_id ORDER BY c.ordinal) AS rn "
        "  FROM cmap.chunk c "
        "  JOIN cmap.source s ON s.id = c.source_id "
        "  WHERE c.embedding IS NOT NULL AND s.origin IS NULL"
        ") ranked WHERE rn <= %s",
        (SIMILARITY_FIRST_CHUNKS,),
    ).fetchall()
    by_source: dict[str, list[list[float]]] = {}
    for source_id, raw in rows:
        by_source.setdefault(str(source_id), []).append(_vector(str(raw)))
    return {source_id: _mean(vectors) for source_id, vectors in by_source.items()}


def _queue_project(conn: Any) -> None:
    """Queue one whole-corpus ``project`` job unless one is waiting."""
    conn.execute(
        "INSERT INTO cmap.job (kind, payload) SELECT 'project', '{}'::jsonb "
        "WHERE NOT EXISTS (SELECT 1 FROM cmap.job "
        "WHERE kind = 'project' AND state = 'queued')"
    )


# Above this many rows to re-read, one pass over each table beats index probes.
_BULK_REFRESH_ROWS = 50_000
_INDEX_PLAN_SETTINGS = (
    "enable_nestloop",
    "enable_indexscan",
    "enable_indexonlyscan",
    "enable_bitmapscan",
)
# The change marks of this run, listed first and joined as a table. #1920: passed
# as one array and tested with ``= ANY`` they took over 12 minutes without a
# result once there were 700,000; joined they take seconds.
_LIST_MARKS_SQL = (
    "INSERT INTO relation_fact_marks (id, mention_id, relation_id, chunk_id) "
    "SELECT id, mention_id, relation_id, chunk_id FROM cmap.relation_fact_dirty"
)


def _marked(column: str) -> str:
    """The distinct rows the listed marks name in ``column``."""
    return (
        f"(SELECT DISTINCT {column} AS id FROM relation_fact_marks "
        f"WHERE {column} IS NOT NULL) d"
    )


# Relations with no kept fact row, plus those a change mark points at.
_STALE_FACT_SQL = (
    "INSERT INTO relation_fact_stale "
    "SELECT r.id FROM cmap.relation r WHERE NOT EXISTS ("
    "SELECT 1 FROM cmap.relation_fact f WHERE f.relation_id = r.id) "
    f"UNION SELECT r.id FROM {_marked('relation_id')} "
    "JOIN cmap.relation r ON r.id = d.id "
    f"UNION SELECT r.id FROM {_marked('mention_id')} "
    "JOIN cmap.relation r ON r.from_mention_id = d.id "
    f"UNION SELECT r.id FROM {_marked('mention_id')} "
    "JOIN cmap.relation r ON r.to_mention_id = d.id "
    f"UNION SELECT r.id FROM {_marked('chunk_id')} "
    "JOIN cmap.relation r ON r.chunk_id = d.id"
)
_REFRESH_FACT_SQL = (
    "INSERT INTO cmap.relation_fact AS kept (relation_id, from_key, to_key, source_id) "
    "SELECT r.id, "
    "COALESCE(fm.entity_id::text, fm.normalized_name || '|' || fm.entity_type), "
    "COALESCE(tm.entity_id::text, tm.normalized_name || '|' || tm.entity_type), "
    "ch.source_id "
    "FROM relation_fact_stale s "
    "JOIN cmap.relation r ON r.id = s.id "
    "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
    "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
    "JOIN cmap.chunk ch ON ch.id = r.chunk_id "
    "ON CONFLICT (relation_id) DO UPDATE SET from_key = EXCLUDED.from_key, "
    "to_key = EXCLUDED.to_key, source_id = EXCLUDED.source_id "
    "WHERE (kept.from_key, kept.to_key, kept.source_id) IS DISTINCT FROM "
    "(EXCLUDED.from_key, EXCLUDED.to_key, EXCLUDED.source_id)"
)


def _refresh_relation_fact(conn: Any) -> None:
    """Bring ``cmap.relation_fact`` up to date (sql/113).

    Only the recompute writes it, one at a time. The change marks are listed
    first: a mark committed later is left for the next run, and every value
    read after the listing includes the changes behind the listed marks.
    """
    conn.execute(
        "CREATE TEMP TABLE IF NOT EXISTS relation_fact_marks "
        "(id bigint, mention_id uuid, relation_id uuid, chunk_id uuid) ON COMMIT DROP"
    )
    conn.execute("TRUNCATE relation_fact_marks")
    conn.execute(_LIST_MARKS_SQL)
    conn.execute("ANALYZE relation_fact_marks")
    conn.execute(
        "CREATE TEMP TABLE IF NOT EXISTS relation_fact_stale (id uuid) ON COMMIT DROP"
    )
    conn.execute("TRUNCATE relation_fact_stale")
    with bulk_read(conn):
        conn.execute(_STALE_FACT_SQL)
        conn.execute("ANALYZE relation_fact_stale")
        count = conn.execute("SELECT count(*) FROM relation_fact_stale").fetchone()[0]
        if count:
            with bulk_read(conn):  # puts the sequential plan back afterwards
                if count <= _BULK_REFRESH_ROWS:  # few rows: look each one up
                    for name in _INDEX_PLAN_SETTINGS:
                        conn.execute("SELECT set_config(%s, 'on', true)", (name,))
                conn.execute(_REFRESH_FACT_SQL)
        conn.execute(
            "DELETE FROM cmap.relation_fact f WHERE NOT EXISTS ("
            "SELECT 1 FROM cmap.relation r WHERE r.id = f.relation_id)"
        )
    conn.execute(
        "DELETE FROM cmap.relation_fact_dirty d USING relation_fact_marks m "
        "WHERE d.id = m.id"
    )


# Start-up and the first project job both want a full recompute, and each reads
# about 5 GB (#1920). Whoever comes first does it; the other sees it was done.
_recompute_lock = threading.Lock()
_recomputed_at: float | None = None


def recompute_if_due(
    due: Callable[[float | None], bool], run: Callable[[], None]
) -> bool:
    """Run one recompute at a time in this process, if ``due`` still says so.

    ``due`` gets the ``time.monotonic()`` of the last one that was committed, or
    None. ``run`` must commit; if it raises, nothing is remembered.
    """
    global _recomputed_at
    with _recompute_lock:
        if not due(_recomputed_at):
            return False
        run()
        _recomputed_at = time.monotonic()
        return True


def recompute_relation_status(conn: Any) -> dict[str, int]:
    """Recompute ``cmap.relation.status`` for every row; return the counts.

    Fact key = (from entity or normalised mention key, rel_type, to entity or
    normalised mention key). The fact is ``superseded`` iff every source of
    every relation row sharing the key is superseded — so a fact that also
    lives in a live source stays ``current`` everywhere (D2 gate). This is
    the only writer of the column (guarded by the SQL trigger).
    """
    # One recompute at a time: two concurrent whole-table updates can deadlock.
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('cmap.status_recompute'))")
    conn.execute("SELECT set_config('cmap.status_recompute', 'on', true)")
    _refresh_relation_fact(conn)
    with bulk_read(conn):
        rows = conn.execute(
            "WITH superseded AS ("
            "  SELECT supersedes_source_id AS source_id FROM cmap.source_version "
            "  WHERE decided_at IS NOT NULL"
            # #1920: keys and sources are kept in relation_fact (sql/113), so
            # neither mention (6.2 GB) nor chunk (2.3 GB) is read here.
            "), fact AS ("
            "  SELECT r.id AS rel_id, r.rel_type, f.source_id, f.from_key, f.to_key"
            "  FROM cmap.relation r"
            "  JOIN cmap.relation_fact f ON f.relation_id = r.id"
            "), verdict AS ("
            "  SELECT from_key, to_key, rel_type,"
            "    CASE WHEN bool_and(source_id IN (SELECT source_id FROM superseded))"
            "      THEN 'superseded' ELSE 'current' END AS status"
            "  FROM fact GROUP BY from_key, to_key, rel_type"
            ")"
            "UPDATE cmap.relation r SET status = v.status"
            " FROM fact f JOIN verdict v USING (from_key, to_key, rel_type)"
            " WHERE f.rel_id = r.id AND r.status IS DISTINCT FROM v.status"
            " RETURNING r.status"
        ).fetchall()
    counts = {"current": 0, "superseded": 0}
    for (status,) in rows:
        counts[str(status)] += 1
    logger.info("relation status recomputed: %s", counts)
    return counts


def decide_supersession(
    conn: Any, source_id: str, supersedes_source_id: str, origin: str
) -> dict[str, Any]:
    """Record (or confirm) one supersession and refresh the computed statuses.

    ``origin`` is how it was decided: ``auto_title`` / ``auto_similarity`` /
    ``admin``. An existing decision is kept (``ON CONFLICT DO NOTHING``) so a
    later stale detection never downgrades an admin decision; confirming a
    pending proposal sets ``origin='admin'`` and stamps ``decided_at``.
    """
    if origin not in (ORIGIN_AUTO_TITLE, ORIGIN_AUTO_SIMILARITY, ORIGIN_ADMIN):
        raise ValueError(f"unknown supersession origin {origin!r}")
    conn.execute(
        "INSERT INTO cmap.source_version "
        "(source_id, supersedes_source_id, origin, decided_at) "
        "VALUES (%s, %s, %s, now()) "
        "ON CONFLICT (source_id, supersedes_source_id) DO UPDATE "
        "SET origin = EXCLUDED.origin, decided_at = now() "
        "WHERE cmap.source_version.decided_at IS NULL",
        (source_id, supersedes_source_id, origin),
    )
    row = conn.execute(
        "SELECT origin, decided_at FROM cmap.source_version "
        "WHERE source_id = %s AND supersedes_source_id = %s",
        (source_id, supersedes_source_id),
    ).fetchone()
    counts = recompute_relation_status(conn)
    _queue_project(conn)
    return {
        "source_id": source_id,
        "supersedes_source_id": supersedes_source_id,
        "origin": str(row[0]) if row is not None else origin,
        "decided_at": row[1].isoformat() if row is not None and row[1] else None,
        "status_counts": counts,
    }


def _propose(conn: Any, source_id: str, supersedes_source_id: str, origin: str) -> bool:
    """Insert one pending proposal (or a decided row) without touching decisions.

    Returns True when a new row was inserted. The reverse direction is refused:
    if the older source already supersedes this one, no contradictory row is
    added.
    """
    if source_id == supersedes_source_id:
        return False
    row = conn.execute(
        "INSERT INTO cmap.source_version "
        "(source_id, supersedes_source_id, origin, decided_at) "
        "SELECT %s, %s, %s, NULL "
        "WHERE NOT EXISTS ("
        "  SELECT 1 FROM cmap.source_version "
        "  WHERE source_id = %s AND supersedes_source_id = %s"
        ") ON CONFLICT (source_id, supersedes_source_id) DO NOTHING "
        "RETURNING source_id",
        (source_id, supersedes_source_id, origin, supersedes_source_id, source_id),
    ).fetchone()
    return row is not None


def detect_title(
    conn: Any,
    source_id: str,
    title: str,
    effective_date: Any,
) -> list[dict[str, Any]]:
    """At-upload title detection: same normalised title ⇒ newer version of X.

    Auto-accepts (``origin='auto_title'``, decided now) only when the title key
    matches, has at least ``AUTO_ACCEPT_MIN_TITLE_TOKENS`` words and the new
    source's date is strictly later. Anything else lands as a pending proposal
    for the one-click confirm. Returns the rows written (decided or pending).
    """
    key = title_key(title)
    if not key:
        return []
    rows = conn.execute(
        "SELECT id::text, title, effective_date FROM cmap.source "
        "WHERE id <> %s AND origin IS NULL",
        (source_id,),
    ).fetchall()
    written: list[dict[str, Any]] = []
    specific = len(key.split()) >= AUTO_ACCEPT_MIN_TITLE_TOKENS
    for other_id, other_title, other_date in rows:
        if title_key(str(other_title)) != key:
            continue
        auto = (
            specific
            and effective_date is not None
            and other_date is not None
            and effective_date > other_date
        )
        if auto:
            decision = decide_supersession(conn, source_id, other_id, ORIGIN_AUTO_TITLE)
            decision["match"] = "title"
            written.append(decision)
        elif _propose(conn, source_id, other_id, ORIGIN_AUTO_TITLE):
            written.append(
                {
                    "source_id": source_id,
                    "supersedes_source_id": other_id,
                    "origin": ORIGIN_AUTO_TITLE,
                    "decided_at": None,
                    "match": "title",
                }
            )
    return written


def detect_similarity(conn: Any, source_id: str) -> list[dict[str, Any]]:
    """First-3-chunk similarity detection (the upload's other arm, D2).

    Runs as soon as the source's chunks are embedded (the earliest moment the
    comparison exists at all). Cosine of the two mean-pooled first-chunk
    vectors >= ``SIMILARITY_THRESHOLD`` with a different content hash ⇒
    pending proposal ``origin='auto_similarity'`` (similarity alone never
    auto-accepts; that stays title+date only). Distinct rows always have
    distinct hashes (``cmap.source.sha256`` is UNIQUE).
    """
    means = _first_chunk_means(conn)
    mine = means.get(source_id)
    if mine is None:
        return []
    written: list[dict[str, Any]] = []
    for other_id, other_mean in means.items():
        if other_id == source_id:
            continue
        if _cosine(mine, other_mean) < SIMILARITY_THRESHOLD:
            continue
        if _propose(conn, source_id, other_id, ORIGIN_AUTO_SIMILARITY):
            written.append(
                {
                    "source_id": source_id,
                    "supersedes_source_id": other_id,
                    "origin": ORIGIN_AUTO_SIMILARITY,
                    "decided_at": None,
                    "match": "similarity",
                }
            )
    return written
