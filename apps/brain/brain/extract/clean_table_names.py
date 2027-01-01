"""Remove the names an earlier full reading left in rows today's table rule skips (#2586).

``old_table_names`` counts them; this removes them, one file per run. Nothing runs it by
itself. Every passage and its text stay, and so does every name

- in a passage a model reads, or in the first 100 passages of a sheet;
- the column rule, or any other rule without a model, took from the row;
- at either end of a link: links are not cleaned here;
- that would lose its last place and is a licensor, a licensed character or a glossary word,
  or has a description, process, decision, finding or correction resting on it (``_stay``).

What goes is saved whole first, in the same transaction (sql/193), and ``--undo`` puts it
back. Parts are small, so a run that stops loses nothing: start it again and it goes on.
What was saved from a file is forgotten when the file is closed or withdrawn, and what was
saved from a passage when its text changes (triggers in sql/193).

Run inside the brain container:

    python -m brain.extract.clean_table_names ID --keep-names FILE   (counts, writes nothing)
    python -m brain.extract.clean_table_names ID --keep-names FILE --rehearse   (one part, timed,
                                                                                 taken back)
    python -m brain.extract.clean_table_names ID --keep-names FILE --act
    python -m brain.extract.clean_table_names ID --undo

``--keep-names FILE`` (one licensed name a line) keeps the last places of these names as well.
Only the undo runs without it.
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

from psycopg import sql

from brain.db import get_pool, lock_entity_writes
from brain.extract.normalize import normalize_name
from brain.extract.old_table_names import (
    ONLY_HERE_SQL,
    count_old_names,
    pieces,
    read_only,
    to_clean_ids,
)
from brain.extract.structured import MODEL
from brain.extract.tables import COLUMN_NOTE, plan_table
from brain.read.cleanup import drop_orphaned

# Files whose rows are the record of an item's approval status, property or decision:
# the licence tracker, the property check, an item list and the approved moves.
NEVER = frozenset(
    {
        "aa307b27-7689-45c8-9230-079f54be1130",
        "d643d416-4e04-4bd9-a72b-34e08cdbe1f5",
        "3f128011-8e0f-4149-8d70-39882a097a70",
        "6bc560cb-4ff7-49c1-8fcf-cdbbb4dd7c9d",
    }
)
PART = 2000  # mentions in one transaction
BUSY = 6  # other statements running at once; above it the run waits
WAIT_SECONDS = 15.0
LONGEST_WAIT = 30 * 60.0
FEWEST_NAMES = 1000  # a shorter list of licensed names is not the real one
LICENSED = ("Licensor", "Property", "Character")

_REMOVABLE_SQL = """
SELECT m.id::text, m.entity_id::text, m.chunk_id::text FROM cmap.mention m
WHERE m.{column} = ANY(%(ids)s::uuid[])
  AND NOT starts_with(COALESCE(m.description, ''), %(note)s)
  AND NOT EXISTS (SELECT 1 FROM cmap.relation r WHERE r.from_mention_id = m.id)
  AND NOT EXISTS (SELECT 1 FROM cmap.relation r WHERE r.to_mention_id = m.id)
  AND NOT EXISTS (SELECT 1 FROM cmap.extraction x WHERE x.chunk_id = m.chunk_id
                  AND x.model = %(model)s AND x.payload->'mention_ids' ? m.id::text)
ORDER BY m.id
"""
_LAST_PLACE_SQL = """
SELECT e.id::text FROM cmap.entity e WHERE e.id = ANY(%s::uuid[])
AND NOT EXISTS (SELECT 1 FROM cmap.mention m
                WHERE m.entity_id = e.id AND NOT m.id = ANY(%s::uuid[]))
"""
# Everything that points at a name and is not itself worked out from its mentions.
_RESTS_ON = (
    ("commitment", "owner_entity_id"),
    ("decision_record", "subject_entity_id"),
    ("decision_record", "decider_role_entity_id"),
    ("decision_record", "decider_person_entity_id"),
    ("flow_step", "step_entity_id"),
    ("flow_step", "performer_entity_id"),
    ("flow_step", "system_entity_id"),
    ("flow_step", "performer_role_entity_id"),
    ("metric_def", "entity_id"),
    ("party", "person_entity_id"),
    ("person_role_map", "person_entity_id"),
    ("person_role_map", "role_entity_id"),
    ("person_role_map", "previous_role_entity_id"),
    ("process_event", "actor_person_entity_id"),
    ("process_event", "actor_role_entity_id"),
    ("process_event_object", "entity_id"),
    ("process_flow", "process_entity_id"),
)
_RESTS_ON_LISTS = (
    ("flow_step", "observed_person_entity_ids"),
    ("gap", "entity_ids"),
    ("insight", "entity_ids"),
)
_RESTS_ON_SQL = " UNION ".join(
    [
        f"SELECT {column}::text FROM cmap.{table} WHERE {column} = ANY(%(ids)s::uuid[])"
        for table, column in _RESTS_ON
    ]
    + [
        f"SELECT u::text FROM cmap.{table}, unnest({column}) u WHERE u = ANY(%(ids)s::uuid[])"
        for table, column in _RESTS_ON_LISTS
    ]
    + [
        "SELECT entity_id::text FROM cmap.entity_alias "
        "WHERE entity_id = ANY(%(ids)s::uuid[]) AND source = 'directory'",
        # A department a person chose; the others come back with the function_assign job.
        "SELECT entity_id::text FROM cmap.entity_function "
        "WHERE entity_id = ANY(%(ids)s::uuid[]) AND origin = 'admin'",
    ]
)
# The last column: other files are behind the description. A file already cleaned of the
# name does not count, or a name in two copies of a list could never go.
_NAMES_SQL = """
SELECT e.id::text, e.entity_type, e.canonical_name, EXISTS (
  SELECT 1 FROM unnest(e.description_sources) s(id) WHERE s.id <> %(source)s
  AND NOT EXISTS (SELECT 1 FROM cmap.removed_mention r
                  WHERE r.source_id = s.id AND r.entity_id = e.id))
FROM cmap.entity e WHERE e.id = ANY(%(ids)s::uuid[])
"""
_FINDING_NAMES_SQL = """
SELECT DISTINCT lower(j #>> '{}') FROM cmap.community c
CROSS JOIN LATERAL jsonb_path_query(c.findings, '$[*].entity_ids[*]') j
"""
_GLOSSARY_SQL = """
SELECT lower(term) FROM cmap.business_term
UNION SELECT lower(a) FROM cmap.business_term, unnest(aliases) a
"""
_OPEN = "retracted_at IS NULL AND visibility_scope = 'workspace'"


class Refused(Exception):
    """This must not be done now; the text says why."""


def _removable(
    conn: Any, ids: list[str], column: str = "chunk_id"
) -> list[tuple[str, str | None, str]]:
    """The mentions in these passages (or, by ``id``, among these) that may go."""
    rows: list[tuple[str, str | None, str]] = conn.execute(
        _REMOVABLE_SQL.format(column=column),
        {"ids": ids, "note": COLUMN_NOTE, "model": MODEL},
    ).fetchall()
    return rows


def _plain(name: str) -> str:
    return " ".join(name.lower().split())


def _stay(conn: Any, source_id: str, ids: list[str], keep: frozenset[str]) -> set[str]:
    """Which of these names must keep the last places they have."""
    if not ids:
        return set()

    def first(query: str, params: Any = None) -> set[str]:
        return {row[0] for row in conn.execute(query, params).fetchall()}

    stay = first(_RESTS_ON_SQL, {"ids": ids})
    findings = first(_FINDING_NAMES_SQL)
    in_use = findings | first(_GLOSSARY_SQL)
    corrected = first(
        "SELECT unnest(ARRAY[target_key, payload->>'pair']) FROM cmap.correction "
        "WHERE active AND target_kind = 'entity'"
    )
    # An earlier part may already have removed the alias the correction used.
    stay.update(
        first(
            "SELECT entity_id::text FROM ("
            "SELECT entity_id, normalized_name, entity_type FROM cmap.entity_alias UNION ALL "
            "SELECT entity_id, normalized_name, entity_type FROM cmap.removed_entity_alias"
            ") a WHERE entity_id = ANY(%s::uuid[]) "
            "AND (normalized_name || '|' || entity_type) = ANY(%s::text[])",
            (ids, list(corrected)),
        )
    )
    names = conn.execute(_NAMES_SQL, {"ids": ids, "source": source_id}).fetchall()
    # A character stored as a product or paper, but known as a licensed name elsewhere.
    licensed = {
        (row[0], row[1])
        for row in conn.execute(
            "SELECT entity_type, normalized_name FROM cmap.entity_alias "
            "WHERE entity_type = ANY(%s) AND normalized_name = ANY(%s)",
            (list(LICENSED), [normalize_name(n[2], kind) for n in names for kind in LICENSED]),
        ).fetchall()
    }
    for entity_id, kind, name, described_elsewhere in names:
        if (
            described_elsewhere
            or kind in LICENSED
            or entity_id in findings
            or name.lower() in in_use
            or _plain(name) in keep
            or f"{normalize_name(name, kind)}|{kind}" in corrected
            or any((other, normalize_name(name, other)) in licensed for other in LICENSED)
        ):
            stay.add(entity_id)
    return stay


def _columns(conn: Any, table: str) -> sql.Composable:
    """The columns of a live table; its saved copy must have them all."""
    live, saved = (
        [
            row[0]
            for row in conn.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = 'cmap' "
                "AND table_name = %s AND is_generated = 'NEVER' ORDER BY ordinal_position",
                (name,),
            ).fetchall()
        ]
        for name in (table, f"removed_{table}")
    )
    if missing := set(live) - set(saved):
        raise Refused(f"cmap.removed_{table} lacks {sorted(missing)}: add them first")
    return sql.SQL(", ").join(map(sql.Identifier, live))


def _save(conn: Any, table: str, where: str, params: dict[str, Any]) -> None:
    """Copy rows of a live table to its ``removed_`` twin. ``t`` is the live row."""
    of_file = table == "mention"
    conn.execute(
        sql.SQL(
            f"INSERT INTO cmap.{{saved}} ({{columns}}{', source_id, cleanup' if of_file else ''}) "
            f"SELECT {{columns}}{', %(source)s, %(cleanup)s' if of_file else ''} "
            f"FROM cmap.{{live}} t WHERE {where} ON CONFLICT DO NOTHING"
        ).format(
            saved=sql.Identifier(f"removed_{table}"),
            live=sql.Identifier(table),
            columns=_columns(conn, table),
        ),
        params,
    )


def _hold_open(conn: Any, source_id: str) -> None:
    """Keep the file as it is until this transaction ends; ``Refused`` if it is not open."""
    if not conn.execute(
        f"SELECT 1 FROM cmap.source WHERE id = %s AND {_OPEN} FOR SHARE", (source_id,)
    ).fetchone():
        raise Refused("this file is closed or withdrawn")


def _clean_part(
    conn: Any,
    source_id: str,
    keep: frozenset[str],
    wanted: list[str],
    *,
    cleanup: str = "table",
) -> Counter[str]:
    """Save and remove these mentions, except what must stay. The caller commits."""
    # The file and its passages first, as whoever closes a file does. Held, so that no
    # word is taken out of them between the saving and the commit.
    _hold_open(conn, source_id)
    conn.execute(
        "SELECT 1 FROM cmap.chunk WHERE id IN ("
        "SELECT chunk_id FROM cmap.mention WHERE id = ANY(%s::uuid[])) ORDER BY id FOR SHARE",
        (wanted,),
    )
    lock_entity_writes(conn, "5min")
    # A link being written waits for this lock, or is seen by the next statement.
    conn.execute(
        "SELECT 1 FROM cmap.mention WHERE id = ANY(%s::uuid[]) ORDER BY id FOR UPDATE",
        (wanted,),
    )
    rows = _removable(conn, wanted, "id")
    names = sorted({row[1] for row in rows if row[1]})
    last = [
        row[0]
        for row in conn.execute(_LAST_PLACE_SQL, (names, [row[0] for row in rows])).fetchall()
    ]
    stay = _stay(conn, source_id, last, keep)
    rows = [row for row in rows if row[1] not in stay]
    out = Counter(stayed=len(wanted) - len(rows))
    if not rows:
        return out
    ids = [row[0] for row in rows]
    touched = {row[1] for row in rows if row[1]}
    going = [entity_id for entity_id in last if entity_id not in stay]
    params = {
        "source": source_id,
        "ids": ids,
        "going": going,
        "touched": sorted(touched),
        "cleanup": cleanup,
    }

    _save(conn, "mention", "t.id = ANY(%(ids)s::uuid[])", params)
    _save(conn, "entity", "t.id = ANY(%(going)s::uuid[])", params)
    _save(
        conn,
        "resolve_decision",
        "t.mention_id = ANY(%(ids)s::uuid[]) OR t.candidate_entity_id = ANY(%(going)s::uuid[])",
        params,
    )
    _save(conn, "entity_alias", "t.entity_id = ANY(%(touched)s::uuid[])", params)
    # What the next department job has to work through because of this part.
    marks = conn.execute(
        "SELECT count(*) FROM unnest(%s::uuid[]) c(id) "
        "JOIN cmap.chunk_function f ON f.chunk_id = c.id",
        ([row[2] for row in rows],),
    ).fetchone()[0]
    removed = conn.execute("DELETE FROM cmap.mention WHERE id = ANY(%s::uuid[])", (ids,)).rowcount
    dropped = drop_orphaned(conn, touched)
    if removed != len(ids) or dropped["entities"] != len(going):
        raise Refused("what was removed is not what was saved; this part was taken back")
    # The saved copy keeps only the aliases that are really gone.
    conn.execute(
        "DELETE FROM cmap.removed_entity_alias r USING cmap.entity_alias a "
        "WHERE r.entity_id = ANY(%s::uuid[]) AND a.entity_id = r.entity_id "
        "AND a.entity_type = r.entity_type AND a.normalized_name = r.normalized_name",
        (sorted(touched),),
    )
    out.update(mentions=removed, names=len(going), department_marks=marks)
    return out


def _wait_while_busy(conn: Any) -> int:
    """Wait until few other statements run; ``Refused`` after half an hour. How many looks it took."""
    started = time.monotonic()
    looks = 0
    while True:
        running = conn.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE state = 'active' "
            "AND backend_type = 'client backend' AND pid <> pg_backend_pid()"
        ).fetchone()[0]
        conn.rollback()
        if running <= BUSY:
            return looks
        if time.monotonic() - started > LONGEST_WAIT:
            raise Refused("the database stayed busy for half an hour; start this again later")
        looks += 1
        time.sleep(WAIT_SECONDS)


def _in_parts(
    parts: Iterable[list[str]],
    work: Callable[[Any, list[str]], Counter[str]],
    *,
    rehearse: bool = False,
) -> dict[str, Any]:
    """Do each part in its own transaction, then rest as long as it took.

    ``rehearse`` does one part and takes it back: its time is the real one.
    """
    total: Counter[str] = Counter()
    slowest = working = 0.0
    done = waits = looks = 0
    for part in parts:
        with get_pool().connection() as conn:
            busy = _wait_while_busy(conn)
            waits, looks = waits + bool(busy), looks + busy
            started = time.monotonic()
            conn.execute("SET LOCAL statement_timeout = '60s'")
            total.update(work(conn, part))
            if rehearse:
                conn.rollback()
            else:
                conn.commit()
        took = time.monotonic() - started
        working, slowest, done = working + took, max(slowest, took), done + 1
        print(json.dumps({"part": done, "seconds": round(took, 1), **total}), flush=True)
        if rehearse:
            break
        time.sleep(min(took, WAIT_SECONDS))
    return {
        "parts": done,
        **total,
        "seconds_working": round(working, 1),
        "seconds_slowest_part": round(slowest, 1),
        "times_it_waited_for_a_busy_database": waits,
        "seconds_waited_for_a_busy_database": looks * WAIT_SECONDS,
    }


def _passages_to_clean(conn: Any, source_id: str) -> list[str]:
    """The passages to clean, or ``Refused``."""
    source_id = str(UUID(source_id))
    if source_id in NEVER:
        raise Refused("this file is a record of item facts and is never cleaned")
    if not conn.execute(
        f"SELECT 1 FROM cmap.source WHERE id = %s AND {_OPEN}", (source_id,)
    ).fetchone():
        raise Refused("this file is closed or withdrawn")
    if conn.execute(
        "SELECT 1 FROM cmap.job WHERE state IN ('queued', 'running') "
        "AND payload->>'source_id' = %s LIMIT 1",
        (source_id,),
    ).fetchone():
        raise Refused("a job for this file is waiting or running")
    passages = conn.execute(
        "SELECT id::text, text, locator FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal",
        (source_id,),
    ).fetchall()
    return to_clean_ids(passages, plan_table(passages).skip)


def count(source_id: str, keep: frozenset[str] = frozenset()) -> dict[str, Any]:
    """What ``act`` would do. Writes nothing."""
    with get_pool().connection() as conn:
        read_only(conn)
        chunks = _passages_to_clean(conn, source_id)
        found = count_old_names(conn, source_id)
        held: Counter[str] = Counter()
        mentions = 0
        for piece in pieces(chunks):
            for _id, entity_id, _chunk in _removable(conn, piece):
                mentions += 1
                if entity_id:
                    held[entity_id] += 1
        last: list[str] = []
        for piece in pieces(sorted(held)):
            last += [
                row[1]
                for row in conn.execute(ONLY_HERE_SQL, (piece, [held[i] for i in piece])).fetchall()
            ]
        stay = _stay(conn, source_id, last, keep)
        conn.rollback()
    # Of a name that stays, the places in earlier parts may still go: one part of them stays.
    kept = sum(held[entity_id] for entity_id in stay)
    return {
        **found,
        "mentions_a_link_or_rule_holds": found["old_mentions"] - mentions,
        "names_that_keep_a_last_place": len(stay),
        "would_remove_at_least": mentions - kept,
        "names_that_would_go": len(last) - len(stay),
    }


def act(
    source_id: str, keep: frozenset[str] = frozenset(), *, rehearse: bool = False
) -> dict[str, Any]:
    """Remove the old names of one file, in parts. Safe to start again."""
    with get_pool().connection() as conn:
        read_only(conn)
        chunks = _passages_to_clean(conn, source_id)
        if missing := count_old_names(conn, source_id)["column_names_missing"]:
            raise Refused(f"{missing} column names are not stored yet")
        conn.rollback()

    def parts() -> Iterator[list[str]]:
        waiting: list[str] = []
        for piece in pieces(chunks):
            with get_pool().connection() as conn:
                read_only(conn)
                waiting += [row[0] for row in _removable(conn, piece)]
                conn.rollback()
            while len(waiting) >= PART:
                yield waiting[:PART]
                waiting = waiting[PART:]
        if waiting:
            yield waiting

    done = _in_parts(
        parts(), lambda conn, part: _clean_part(conn, source_id, keep, part), rehearse=rehearse
    )
    if rehearse:
        return {"taken_back": True, **done}
    with get_pool().connection() as conn:
        read_only(conn)
        saved = conn.execute(
            "SELECT count(*), COALESCE(sum(pg_column_size(r.*)), 0) "
            "FROM cmap.removed_mention r WHERE r.source_id = %s AND r.cleanup = 'table'",
            (source_id,),
        ).fetchall()[0]
        conn.rollback()
    return {**done, "saved_mentions": saved[0], "saved_bytes": int(saved[1])}


def _put_back(conn: Any, table: str, where: str, params: dict[str, Any]) -> int:
    """Copy saved rows to their live table; ``t`` is the saved row."""
    done: int = conn.execute(
        sql.SQL(
            "INSERT INTO cmap.{live} ({columns}) SELECT {columns} FROM cmap.{saved} t "
            f"WHERE {where} ON CONFLICT DO NOTHING"
        ).format(
            live=sql.Identifier(table),
            saved=sql.Identifier(f"removed_{table}"),
            columns=_columns(conn, table),
        ),
        params,
    ).rowcount
    return done


def _join_newer(conn: Any, names: list[str]) -> None:
    """Saved names that a later document brought back as a new entry join that entry."""
    keys = [
        (kind, normalize_name(name, kind), old)
        for old, kind, name in conn.execute(
            "SELECT id::text, entity_type, canonical_name FROM cmap.removed_entity "
            "WHERE id = ANY(%s::uuid[])",
            (names,),
        ).fetchall()
    ]
    if not keys:
        return
    for old, new in conn.execute(
        "SELECT k.old, a.entity_id FROM unnest(%s::text[], %s::text[], %s::uuid[]) "
        "k(kind, name, old) JOIN cmap.entity_alias a "
        "ON a.entity_type = k.kind AND a.normalized_name = k.name AND a.entity_id <> k.old",
        [list(column) for column in zip(*keys, strict=True)],
    ).fetchall():
        for table in ("removed_mention", "removed_entity_alias"):
            conn.execute(f"UPDATE cmap.{table} SET entity_id = %s WHERE entity_id = %s", (new, old))
        conn.execute(
            "DELETE FROM cmap.removed_resolve_decision WHERE candidate_entity_id = %s", (old,)
        )
        conn.execute("DELETE FROM cmap.removed_entity WHERE id = %s", (old,))


def _put_names_back(conn: Any, names: list[str]) -> int:
    """A description comes back only if every file it was written from is recorded and open."""
    params = {"names": names}
    conn.execute(
        "UPDATE cmap.removed_entity e SET description = NULL, described_at_count = 0, "
        "rewrite_sources = NULL, description_sources = NULL "
        "WHERE e.id = ANY(%(names)s::uuid[]) AND e.description IS NOT NULL "
        "AND (COALESCE(cardinality(e.description_sources), 0) = 0 OR EXISTS ("
        "SELECT 1 FROM unnest(e.description_sources) s(id) WHERE NOT EXISTS ("
        f"SELECT 1 FROM cmap.source o WHERE o.id = s.id AND {_OPEN})))",
        params,
    )
    conn.execute(
        "DELETE FROM cmap.translation t USING cmap.removed_entity e "
        "WHERE e.id = ANY(%(names)s::uuid[]) AND e.description IS NULL "
        "AND t.kind = 'entity' AND t.ref_id = e.id",
        params,
    )
    done = _put_back(conn, "entity", "t.id = ANY(%(names)s::uuid[])", params)
    conn.execute("DELETE FROM cmap.removed_entity WHERE id = ANY(%(names)s::uuid[])", params)
    return done


def _put_aliases_back(conn: Any, names: list[str]) -> int:
    """The aliases a live mention uses again; all that are left with the name's last place."""
    back = [
        (kind, alias, entity_id)
        for kind, alias, entity_id, canonical, due in conn.execute(
            "SELECT a.entity_type, a.normalized_name, a.entity_id::text, e.canonical_name, "
            "COALESCE(a.source, 'resolve') <> 'resolve' OR EXISTS ("
            "SELECT 1 FROM cmap.mention m WHERE m.entity_id = a.entity_id "
            "AND m.normalized_name = a.normalized_name) OR NOT EXISTS ("
            "SELECT 1 FROM cmap.removed_mention m WHERE m.entity_id = a.entity_id) "
            "FROM cmap.removed_entity_alias a JOIN cmap.entity e ON e.id = a.entity_id "
            "WHERE a.entity_id = ANY(%s::uuid[])",
            (names,),
        ).fetchall()
        if due or normalize_name(canonical, kind) == alias
    ]
    if not back:
        return 0
    params = dict(
        zip(("kinds", "aliases", "names"), map(list, zip(*back, strict=True)), strict=True)
    )
    these = (
        "(t.entity_type, t.normalized_name, t.entity_id) IN ("
        "SELECT * FROM unnest(%(kinds)s::text[], %(aliases)s::text[], %(names)s::uuid[]))"
    )
    done = _put_back(conn, "entity_alias", these, params)
    conn.execute(f"DELETE FROM cmap.removed_entity_alias t WHERE {these}", params)
    return done


def _undo_part(
    conn: Any, source_id: str, ids: list[str], *, cleanup: str = "table"
) -> Counter[str]:
    from brain.resolve.resolve import mark_for_recount  # as in brain.read.cleanup

    _hold_open(conn, source_id)
    lock_entity_writes(conn, "5min")
    # Another undo and cleanup could have reused these IDs since the initial read.
    ids = [
        row[0]
        for row in conn.execute(
            "SELECT id::text FROM cmap.removed_mention WHERE source_id = %s "
            "AND cleanup = %s AND id = ANY(%s::uuid[]) FOR UPDATE",
            (source_id, cleanup, ids),
        ).fetchall()
    ]
    if not ids:
        return Counter()
    # Emptying the saved copy here is not forgetting (sql/193).
    conn.execute("SELECT set_config('brain.undo_removed', 'on', true)")
    params: dict[str, Any] = {"ids": ids}
    of_these = (
        "SELECT DISTINCT entity_id::text FROM cmap.removed_mention WHERE id = ANY(%s::uuid[])"
    )

    def names() -> list[str]:
        return sorted(row[0] for row in conn.execute(of_these, (ids,)).fetchall() if row[0])

    _join_newer(conn, names())
    out = Counter(names=_put_names_back(conn, names()))
    # A name merged into another one since then is gone: its places are matched again.
    conn.execute(
        "UPDATE cmap.removed_mention m SET entity_id = NULL WHERE m.id = ANY(%(ids)s::uuid[]) "
        "AND NOT EXISTS (SELECT 1 FROM cmap.entity e WHERE e.id = m.entity_id)",
        params,
    )
    params["names"] = touched = names()
    out["mentions"] = _put_back(conn, "mention", "t.id = ANY(%(ids)s::uuid[])", params)
    conn.execute("DELETE FROM cmap.removed_mention WHERE id = ANY(%(ids)s::uuid[])", params)
    out["aliases"] = _put_aliases_back(conn, touched)
    decided = (
        "(t.mention_id = ANY(%(ids)s::uuid[]) OR t.candidate_entity_id = ANY(%(names)s::uuid[])) "
        "AND EXISTS (SELECT 1 FROM cmap.mention m WHERE m.id = t.mention_id) "
        "AND EXISTS (SELECT 1 FROM cmap.entity e WHERE e.id = t.candidate_entity_id)"
    )
    out["match_decisions"] = _put_back(conn, "resolve_decision", decided, params)
    conn.execute(f"DELETE FROM cmap.removed_resolve_decision t WHERE {decided}", params)
    if touched:
        mark_for_recount(conn, set(touched))
    return out


def undo(source_id: str) -> dict[str, Any]:
    """Put back all that was removed from one file. Safe to start again.

    The names' departments come back with the next ``function_assign`` job, which the
    returning mentions are noted for (sql/190).
    """
    with get_pool().connection() as conn:
        read_only(conn)
        ids = [
            row[0]
            for row in conn.execute(
                "SELECT id::text FROM cmap.removed_mention WHERE source_id = %s "
                "AND cleanup = 'table' ORDER BY id",
                (source_id,),
            ).fetchall()
        ]
        if (
            not ids
            and not conn.execute(
                f"SELECT 1 FROM cmap.source WHERE id = %s AND {_OPEN}", (source_id,)
            ).fetchone()
        ):
            raise Refused("this file is closed or withdrawn")
        conn.rollback()
    return _in_parts(
        (ids[at : at + PART] for at in range(0, len(ids), PART)),
        lambda conn, part: _undo_part(conn, source_id, part),
    )


def _names_to_keep(file: Path | None) -> frozenset[str]:
    if file is None:
        raise Refused("the list of licensed names is missing: give it with --keep-names")
    names = frozenset(map(_plain, file.read_text(encoding="utf-8").splitlines())) - {""}
    if len(names) < FEWEST_NAMES:
        raise Refused(f"the list has {len(names)} names; a real one has at least {FEWEST_NAMES}")
    return names


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source_id", metavar="ID")
    how = parser.add_mutually_exclusive_group()
    how.add_argument("--rehearse", action="store_true")
    how.add_argument("--act", action="store_true")
    how.add_argument("--undo", action="store_true")
    parser.add_argument("--keep-names", type=Path, metavar="FILE")
    args = parser.parse_args()
    try:
        if args.undo:
            found = undo(args.source_id)
        else:
            keep = _names_to_keep(args.keep_names)
            if args.act or args.rehearse:
                found = act(args.source_id, keep, rehearse=args.rehearse)
            else:
                found = count(args.source_id, keep)
    except Refused as exc:
        print(json.dumps({"source_id": args.source_id, "refused": str(exc)}))
        raise SystemExit(1) from None
    print(json.dumps({"source_id": args.source_id, **found}, ensure_ascii=False))


if __name__ == "__main__":
    main()
