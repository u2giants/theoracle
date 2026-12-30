"""Relation-quality metric (#768 Step 3.4). Read-only SQL, zero LLM.

It says how much of the map is the vague catch-all ``APPLIES_TO`` versus real
structural edges, overall and per business function. A relation belongs to a
function through its chunk (``cmap.chunk_function``). Only active relations
count: ``status='current'`` and not expired or retracted (Step 3.3).

"Who does what" counts relations with a Person or Role on one end and a
Process, Step or Decision on the other. Step 3.1's ``cmap.person_role_map``
links are not relations; they are reported separately as
``person_role_links``.

Counting the whole map in one statement ran past four minutes and the page
failed (#2293). So job ``relation_quality`` counts it once a week, or when an
administrator asks, in short statements, and keeps the result in its own job
record. The page only reads that.

Use ``cmap.relation_fact`` (sql/113) where available. Only relations awaiting
their first status recompute need mention lookups, since joining the full
mention table ran past the statement timeout (#1920).
"""

from __future__ import annotations

import logging
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from brain.db import get_pool
from brain.questions import pause_job_thread

logger = logging.getLogger(__name__)

JOB = "relation_quality"
CATCH_ALL = "APPLIES_TO"
ACTOR_TYPES = frozenset({"Person", "Role"})
WORK_TYPES = frozenset({"Process", "Step", "Decision"})
STEP_TYPES = frozenset({"Step", "Process"})
COVERAGE_TYPES = ("Person", "Role", "Process", "Step")
CHUNKS_PER_READ = 500
ENTITIES_PER_READ = 5000
READ_TIMEOUT = "30s"
# The scope of the whole map, beside the function ids.
ALL = ""
# The weekly count starts in the night to Sunday, New York time: it reads the
# disk for about half an hour, and the figure changes slowly.
NIGHT_HOURS = range(1, 6)
_FIRST = "00000000-0000-0000-0000-000000000000"

_CHUNKS = (
    "SELECT DISTINCT chunk_id FROM cmap.relation WHERE chunk_id > %s::uuid "
    "ORDER BY chunk_id LIMIT %s"
)
_EDGES = """
WITH keyed AS (
  -- A key is the entity's id, or "name|type" for a mention not linked to one.
  SELECT r.chunk_id, r.rel_type,
    CASE WHEN f.relation_id IS NULL THEN
      (SELECT m.entity_id FROM cmap.mention m WHERE m.id = r.from_mention_id)
      WHEN position('|' IN f.from_key) = 0 THEN f.from_key::uuid END AS from_id,
    CASE WHEN f.relation_id IS NULL THEN
      (SELECT m.entity_id FROM cmap.mention m WHERE m.id = r.to_mention_id)
      WHEN position('|' IN f.to_key) = 0 THEN f.to_key::uuid END AS to_id
  FROM cmap.relation r
  LEFT JOIN cmap.relation_fact f ON f.relation_id = r.id
  WHERE r.chunk_id = ANY(%s::uuid[])
    AND r.status = 'current' AND r.valid_to IS NULL AND r.retracted_at IS NULL
)
SELECT k.chunk_id::text, k.rel_type, ef.id::text, ef.entity_type, et.id::text, et.entity_type
FROM keyed k
LEFT JOIN cmap.entity ef ON ef.id = k.from_id
LEFT JOIN cmap.entity et ON et.id = k.to_id
"""
_ENTITIES = """
SELECT e.id::text, e.entity_type,
  ARRAY(SELECT x.function_id::text FROM cmap.entity_function x WHERE x.entity_id = e.id)
FROM cmap.entity e
WHERE e.id > %s::uuid AND e.entity_type = ANY(%s) ORDER BY e.id LIMIT %s
"""


class _Tally:
    """The counts of one scope: the whole map or one function."""

    def __init__(self) -> None:
        self.by_type: Counter[str] = Counter()
        self.who = 0
        self.steps = 0
        self.entities: Counter[str] = Counter()
        self.linked: Counter[str] = Counter()
        self.person_role_links = 0

    def add(self, rel_type: str, ends: tuple[str | None, str | None]) -> None:
        self.by_type[rel_type] += 1
        a, b = ends
        self.who += (a in ACTOR_TYPES and b in WORK_TYPES) or (
            b in ACTOR_TYPES and a in WORK_TYPES
        )
        self.steps += a in STEP_TYPES and b in STEP_TYPES and "Step" in ends

    def summary(self) -> dict[str, Any]:
        total = self.by_type.total()
        catch_all = self.by_type[CATCH_ALL]
        return {
            "total": total,
            "by_type": dict(self.by_type.most_common()),
            "catch_all": catch_all,
            "catch_all_share": round(catch_all / total, 4) if total else 0.0,
            "who_does_what": self.who,
            "step_to_step": self.steps,
            "coverage": {
                kind: {
                    "total": self.entities[kind],
                    "with_relation": self.linked[kind],
                    "share": round(self.linked[kind] / self.entities[kind], 4)
                    if self.entities[kind]
                    else 0.0,
                }
                for kind in COVERAGE_TYPES
            },
        }


def _read(statement: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    """One short statement; a question asked meanwhile goes first."""
    pause_job_thread()
    with get_pool().connection() as conn:
        conn.execute("SELECT set_config('statement_timeout', %s, true)", (READ_TIMEOUT,))
        rows = conn.execute(statement, params).fetchall()
        conn.commit()
    return rows


def _chunk_batches() -> Iterator[list[str]]:
    last = _FIRST
    while chunks := [str(row[0]) for row in _read(_CHUNKS, (last, CHUNKS_PER_READ))]:
        yield chunks
        last = chunks[-1]


def _count_edges(tallies: dict[str, _Tally], linked: sqlite3.Connection) -> None:
    for chunks in _chunk_batches():
        scopes: dict[str, list[str]] = {}
        for chunk_id, function_id in _read(
            "SELECT chunk_id::text, function_id::text FROM cmap.chunk_function "
            "WHERE chunk_id = ANY(%s::uuid[])",
            (chunks,),
        ):
            if function_id in tallies:
                scopes.setdefault(chunk_id, [ALL]).append(function_id)
        for chunk_id, rel_type, from_id, from_type, to_id, to_type in _read(_EDGES, (chunks,)):
            for scope in scopes.get(chunk_id, [ALL]):
                tallies[scope].add(rel_type, (from_type, to_type))
                linked.executemany(
                    "INSERT OR IGNORE INTO linked VALUES (?, ?)",
                    [
                        (entity_id, scope)
                        for entity_id, kind in ((from_id, from_type), (to_id, to_type))
                        if kind in COVERAGE_TYPES
                    ],
                )


def _count_coverage(tallies: dict[str, _Tally], linked: sqlite3.Connection) -> None:
    last = _FIRST
    while rows := _read(_ENTITIES, (last, list(COVERAGE_TYPES), ENTITIES_PER_READ)):
        for entity_id, kind, functions in rows:
            touched = {
                scope
                for (scope,) in linked.execute(
                    "SELECT scope FROM linked WHERE id = ?", (entity_id,)
                )
            }
            for scope in (ALL, *functions):
                if scope in tallies:
                    tallies[scope].entities[kind] += 1
                    tallies[scope].linked[kind] += scope in touched
        last = rows[-1][0]


def count_relations() -> dict[str, Any]:
    """Count the whole map: overall and for every active function."""
    version = _read("SELECT COALESCE(max(version), 0) FROM cmap.graph_version")[0][0]
    functions = _read(
        "SELECT id::text, key, name FROM cmap.function WHERE active ORDER BY sort, name"
    )
    tallies = {scope: _Tally() for scope in (ALL, *(row[0] for row in functions))}
    # Which names have a relation is kept on disk (SQLite deletes the file).
    with closing(sqlite3.connect("")) as linked:
        linked.execute(
            "CREATE TABLE linked (id TEXT, scope TEXT, PRIMARY KEY (id, scope)) WITHOUT ROWID"
        )
        _count_edges(tallies, linked)
        _count_coverage(tallies, linked)
    tallies[ALL].person_role_links = _read("SELECT count(*) FROM cmap.person_role_map")[0][0]
    # A link belongs to a function when either end does.
    for function_id, links in _read(
        "SELECT x.function_id::text, count(DISTINCT m.person_entity_id) "
        "FROM cmap.person_role_map m JOIN cmap.entity_function x "
        "ON x.entity_id IN (m.person_entity_id, m.role_entity_id) GROUP BY 1"
    ):
        if function_id in tallies:
            tallies[function_id].person_role_links = links
    return {
        "counted_at": datetime.now(UTC).isoformat(),
        "graph_version": version,
        "overall": tallies[ALL].summary(),
        "person_role_links": tallies[ALL].person_role_links,
        "functions": [
            {
                "id": function_id,
                "key": key,
                "name": name,
                "person_role_links": tallies[function_id].person_role_links,
                **tallies[function_id].summary(),
            }
            for function_id, key, name in functions
        ],
    }


def stored_quality(conn: Any) -> dict[str, Any] | None:
    """The newest stored count with its time, or None before the first."""
    row = conn.execute(
        "SELECT payload->'result' FROM cmap.job WHERE kind = %s AND state = 'done' "
        "AND payload ? 'result' ORDER BY finished_at DESC LIMIT 1",
        (JOB,),
    ).fetchone()
    if row is not None:
        return dict(row[0])
    # Until the first count, the one an evaluation run kept.
    row = conn.execute(
        "SELECT models->'relation_quality', created_at FROM cmap.eval_run "
        "WHERE models ? 'relation_quality' ORDER BY created_at DESC LIMIT 1"
    ).fetchone()
    return {"counted_at": row[1].isoformat(), **row[0]} if row is not None else None


def handle_relation_quality(job: dict[str, Any]) -> None:
    """Job ``relation_quality``: count the map and keep the result in the job."""
    result = count_relations()
    with get_pool().connection() as conn:
        conn.execute(
            "UPDATE cmap.job SET payload = jsonb_set(payload, '{result}', %s) WHERE id = %s",
            (Jsonb(result), job["id"]),
        )
        conn.commit()
    logger.info("relation quality counted: %s", result["overall"])


def being_counted(conn: Any) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM cmap.job WHERE kind = %s AND state IN ('queued', 'running') LIMIT 1",
            (JOB,),
        ).fetchone()
        is not None
    )


def _new_york_now() -> datetime:
    return datetime.now(ZoneInfo("America/New_York"))


def queue_weekly_count(conn: Any) -> bool:
    """Queue the count of this week, once, in the night to Sunday."""
    now = _new_york_now()
    if now.isoweekday() != 7 or now.hour not in NIGHT_HOURS:
        return False
    return queue_count(conn, not_within_hours=12)


def queue_count(conn: Any, *, not_within_hours: int = 0) -> bool:
    """Queue one count, unless one is waiting, running or was queued lately."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (JOB,))
    row = conn.execute(
        "INSERT INTO cmap.job (kind, payload) SELECT %s, '{}'::jsonb "
        "WHERE NOT EXISTS (SELECT 1 FROM cmap.job WHERE kind = %s "
        "AND (state IN ('queued', 'running') "
        "OR created_at > now() - make_interval(hours => %s))) RETURNING id",
        (JOB, JOB, not_within_hours),
    ).fetchone()
    conn.commit()
    return row is not None
