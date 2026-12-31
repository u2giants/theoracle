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

Run inside the brain container:

    python -m brain.extract.clean_table_names ID          (counts, writes nothing)
    python -m brain.extract.clean_table_names ID --act
    python -m brain.extract.clean_table_names ID --undo
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from typing import Any
from uuid import UUID

from psycopg import sql

from brain.corrections import entity_key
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
        "WHERE entity_id = ANY(%(ids)s::uuid[]) AND source = 'directory'"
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
_CORRECTED_KEYS_SQL = """
SELECT target_key FROM cmap.correction WHERE active AND target_kind = 'entity'
UNION SELECT payload->>'pair' FROM cmap.correction
WHERE active AND target_kind = 'entity' AND action IN ('merge', 'split', 'reject')
  AND payload ? 'pair'
"""
_CORRECTED_ALIAS = f"t.normalized_name || '|' || t.entity_type IN ({_CORRECTED_KEYS_SQL})"
_GLOSSARY_SQL = """
SELECT lower(term) FROM cmap.business_term
UNION SELECT lower(a) FROM cmap.business_term, unnest(aliases) a
"""
_CHUNK_OF_NAME = (
    "(SELECT r.chunk_id FROM cmap.removed_mention r "
    "WHERE r.source_id = %(source)s AND r.entity_id = t.{} LIMIT 1)"
)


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


def _stay(conn: Any, source_id: str, ids: list[str]) -> set[str]:
    """Which of these names must keep the last places they have."""
    if not ids:
        return set()

    def first(query: str, params: Any = None) -> set[str]:
        return {row[0] for row in conn.execute(query, params).fetchall()}

    stay = first(_RESTS_ON_SQL, {"ids": ids})
    findings = first(_FINDING_NAMES_SQL)
    in_use = findings | first(_GLOSSARY_SQL)
    corrected = first(_CORRECTED_KEYS_SQL)
    stay.update(
        first(
            "SELECT t.entity_id::text FROM cmap.entity_alias t "
            f"WHERE t.entity_id = ANY(%s::uuid[]) AND {_CORRECTED_ALIAS}",
            (ids,),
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
            or name.lower() in in_use
            or entity_id in findings
            or entity_key(name, kind) in corrected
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


def _save(conn: Any, table: str, where: str, chunk: str | None, params: dict[str, Any]) -> None:
    """Copy rows of a live table to its ``removed_`` twin. ``t`` is the live row."""
    conn.execute(
        sql.SQL(
            f"INSERT INTO cmap.{{saved}} ({{columns}}, source_id{', saved_chunk' if chunk else ''}) "
            f"SELECT {{columns}}, %(source)s{', ' + chunk if chunk else ''} "
            f"FROM cmap.{{live}} t WHERE {where}"
        ).format(
            saved=sql.Identifier(f"removed_{table}"),
            live=sql.Identifier(table),
            columns=_columns(conn, table),
        ),
        params,
    )


def _clean_part(conn: Any, source_id: str, wanted: list[str]) -> Counter[str]:
    """Save and remove these mentions, except what must stay. The caller commits."""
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
    stay = _stay(conn, source_id, last)
    rows = [row for row in rows if row[1] not in stay]
    out = Counter(stayed=len(wanted) - len(rows))
    if not rows:
        return out
    ids = [row[0] for row in rows]
    touched = {row[1] for row in rows if row[1]}
    going = [entity_id for entity_id in last if entity_id not in stay]
    params = {"source": source_id, "ids": ids, "going": going, "touched": sorted(touched)}

    _save(conn, "mention", "t.id = ANY(%(ids)s::uuid[])", None, params)
    _save(conn, "entity", "t.id = ANY(%(going)s::uuid[])", _CHUNK_OF_NAME.format("id"), params)
    _save(
        conn,
        "resolve_decision",
        "t.mention_id = ANY(%(ids)s::uuid[]) OR t.candidate_entity_id = ANY(%(going)s::uuid[])",
        "COALESCE((SELECT r.chunk_id FROM cmap.removed_mention r WHERE r.id = t.mention_id), "
        + _CHUNK_OF_NAME.format("candidate_entity_id")
        + ")",
        params,
    )
    _save(
        conn,
        "entity_alias",
        "t.entity_id = ANY(%(touched)s::uuid[]) AND NOT EXISTS ("
        "SELECT 1 FROM cmap.removed_entity_alias r "
        "WHERE r.entity_type = t.entity_type AND r.normalized_name = t.normalized_name)",
        _CHUNK_OF_NAME.format("entity_id"),
        params,
    )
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
    # An earlier part may remove the last mention of a corrected alias before
    # the entity itself reaches its last place. Keep that correction reachable.
    _put_back(
        conn,
        "entity_alias",
        "t.source_id = %(source)s AND t.entity_id = ANY(%(touched)s::uuid[]) "
        f"AND {_CORRECTED_ALIAS} AND EXISTS (SELECT 1 FROM cmap.entity e WHERE e.id = t.entity_id)",
        params,
    )
    # The saved copy keeps only the aliases that are really gone.
    conn.execute(
        "DELETE FROM cmap.removed_entity_alias r USING cmap.entity_alias a "
        "WHERE r.entity_id = ANY(%s::uuid[]) AND a.entity_type = r.entity_type "
        "AND a.normalized_name = r.normalized_name",
        (sorted(touched),),
    )
    out.update(mentions=removed, names=len(going), department_marks=marks)
    return out


def _wait_while_busy(conn: Any) -> float:
    """Wait until few other statements run; ``Refused`` after half an hour."""
    started = time.monotonic()
    while True:
        running = conn.execute(
            "SELECT count(*) FROM pg_stat_activity WHERE state = 'active' "
            "AND backend_type = 'client backend' AND pid <> pg_backend_pid()"
        ).fetchone()[0]
        conn.rollback()
        waited = time.monotonic() - started
        if running <= BUSY:
            return waited
        if waited > LONGEST_WAIT:
            raise Refused("the database stayed busy for half an hour; start this again later")
        time.sleep(WAIT_SECONDS)


def _in_parts(
    parts: Iterable[list[str]], work: Callable[[Any, list[str]], Counter[str]]
) -> dict[str, Any]:
    """Do each part in its own transaction, then rest as long as it took."""
    total: Counter[str] = Counter()
    slowest = waited = working = 0.0
    done = 0
    for part in parts:
        with get_pool().connection() as conn:
            waited += _wait_while_busy(conn)
            started = time.monotonic()
            conn.execute("SET LOCAL statement_timeout = '60s'")
            total.update(work(conn, part))
            conn.commit()
        took = time.monotonic() - started
        working, slowest, done = working + took, max(slowest, took), done + 1
        print(json.dumps({"part": done, "seconds": round(took, 1), **total}), flush=True)
        time.sleep(min(took, WAIT_SECONDS))
    return {
        "parts": done,
        **total,
        "seconds_working": round(working, 1),
        "seconds_slowest_part": round(slowest, 1),
        "seconds_waited_for_a_busy_database": round(waited, 1),
    }


def _passages_to_clean(conn: Any, source_id: str) -> list[str]:
    """The passages to clean, or ``Refused``."""
    source_id = str(UUID(source_id))
    if source_id in NEVER:
        raise Refused("this file is a record of item facts and is never cleaned")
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


def count(source_id: str) -> dict[str, Any]:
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
        stay = _stay(conn, source_id, last)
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


def act(source_id: str) -> dict[str, Any]:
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

    done = _in_parts(parts(), lambda conn, part: _clean_part(conn, source_id, part))
    with get_pool().connection() as conn:
        read_only(conn)
        saved = conn.execute(
            "SELECT count(*), COALESCE(sum(pg_column_size(r.*)), 0) "
            "FROM cmap.removed_mention r WHERE r.source_id = %s",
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


def _undo_part(conn: Any, ids: list[str]) -> Counter[str]:
    from brain.resolve.resolve import mark_for_recount  # as in brain.read.cleanup

    lock_entity_writes(conn, "5min")
    params = {"ids": ids}
    of_these = (
        "t.id IN (SELECT r.entity_id FROM cmap.removed_mention r WHERE r.id = ANY(%(ids)s::uuid[]))"
    )
    names = _put_back(conn, "entity", of_these, params)
    conn.execute(f"DELETE FROM cmap.removed_entity t WHERE {of_these}", params)
    # A name merged into another one since then is gone: its places are matched again.
    conn.execute(
        "UPDATE cmap.removed_mention m SET entity_id = NULL WHERE m.id = ANY(%(ids)s::uuid[]) "
        "AND NOT EXISTS (SELECT 1 FROM cmap.entity e WHERE e.id = m.entity_id)",
        params,
    )
    mentions = _put_back(conn, "mention", "t.id = ANY(%(ids)s::uuid[])", params)
    touched = {
        row[0]
        for row in conn.execute(
            "DELETE FROM cmap.removed_mention WHERE id = ANY(%(ids)s::uuid[]) "
            "RETURNING entity_id::text",
            params,
        ).fetchall()
        if row[0]
    }
    if touched:
        mark_for_recount(conn, touched)
    return Counter(names=names, mentions=mentions)


def undo(source_id: str) -> dict[str, Any]:
    """Put back all that was removed from one file. Safe to start again."""
    with get_pool().connection() as conn:
        read_only(conn)
        if conn.execute(
            "SELECT 1 FROM cmap.source WHERE id = %s AND retracted_at IS NOT NULL", (source_id,)
        ).fetchone():
            raise Refused("this file has been withdrawn")
        ids = [
            row[0]
            for row in conn.execute(
                "SELECT id::text FROM cmap.removed_mention WHERE source_id = %s ORDER BY id",
                (source_id,),
            ).fetchall()
        ]
        conn.rollback()
    done = _in_parts((ids[at : at + PART] for at in range(0, len(ids), PART)), _undo_part)
    # Last, when every mention and name these point at is back.
    of_the_file = "t.source_id = %(source)s AND EXISTS (SELECT 1 FROM cmap.entity e WHERE e.id = t."
    params = {"source": source_id}
    with get_pool().connection() as conn:
        conn.execute("SET LOCAL statement_timeout = '60s'")
        lock_entity_writes(conn, "5min")
        done["aliases"] = _put_back(conn, "entity_alias", of_the_file + "entity_id)", params)
        # Either endpoint can be the last one restored, in a different file
        # from the one that saved the decision. Retire only ready pairs.
        ready = """
            EXISTS (SELECT 1 FROM cmap.entity e WHERE e.id = t.candidate_entity_id)
            AND EXISTS (SELECT 1 FROM cmap.mention m WHERE m.id = t.mention_id)
            AND (t.source_id = %(source)s OR EXISTS (
                SELECT 1 FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id
                WHERE c.source_id = %(source)s
                  AND (m.id = t.mention_id OR m.entity_id = t.candidate_entity_id)))
        """
        done["match_decisions"] = _put_back(conn, "resolve_decision", ready, params)
        conn.execute("DELETE FROM cmap.removed_entity_alias WHERE source_id = %(source)s", params)
        conn.execute(f"DELETE FROM cmap.removed_resolve_decision t WHERE {ready}", params)
        conn.commit()
    return done


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source_id", metavar="ID")
    how = parser.add_mutually_exclusive_group()
    how.add_argument("--act", action="store_true")
    how.add_argument("--undo", action="store_true")
    args = parser.parse_args()
    work = act if args.act else undo if args.undo else count
    try:
        found = work(args.source_id)
    except Refused as exc:
        print(json.dumps({"source_id": args.source_id, "refused": str(exc)}))
        raise SystemExit(1) from None
    print(json.dumps({"source_id": args.source_id, **found}, ensure_ascii=False))


if __name__ == "__main__":
    main()
