"""Join double names and move first names, from a count someone has read (#520 G3).

Never decides by itself: it carries out pairs of a finished ``count_repairs``
report, or pairs named in the job, a few per run, and leaves out what the job
names. Queued by hand as a
``resolve`` job, ``{"mode": "count_repairs", ...}`` with:

- ``"step": "join", "report": <count job>``: double entries become one;
- ``"step": "join", "pairs": [[<goes>, <stays>], ...]``: the same for pairs someone
  read that no count finds, as one person's nickname and full name;
- ``"step": "split", "splits": [[<entry>, <name it keeps>, [[<new name>, [<learned
  spelling>, ...]], ...]], ...]``: an entry that holds several things keeps one and
  gives each other thing an entry of its own, with the spellings named here;
- ``"step": "move", "report": <count job>, "after": <name>``: a first name goes
  to the person its document names in full;
- ``"step": "numbers"``: short bare numbers leave the entries they joined
  (``number_cleanup``); a count only, unless ``"apply": true``;
- ``"step": "undo", "of": <job>``: puts back what that job changed. Undo the
  newest job first;
- ``"step": "accept", "of": <job>``: someone read the result, so what is kept to
  undo that job is removed.

``"limit"`` is the number of pairs (default 5), ``"leave_out"`` and ``"only"`` are
entity ids. ``cmap.entity_repair`` keeps what each job changed, accepted or not at most
``KEEP_DAYS`` days: a source withdrawn since must not live on there. A stopped
job may run again: it goes on where it was.

A mention keeps its document, so who may read it does not change. A description
may rest on any mention its entry had, and a withdrawal finds it through those
mentions; so whoever loses mentions loses the description too, and it is
written again.
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from fastapi import HTTPException
from psycopg.types.json import Json

from brain.corrections import invalidate_function_counts, load_corrections
from brain.db import get_pool, lock_entity_writes
from brain.extract.normalize import normalize_name
from brain.resolve.number_cleanup import clean_numbers, put_numbers_back

logger = logging.getLogger(__name__)

DEFAULT_LIMIT = 5
BATCH = 500
SPLIT = "split"  # a row per new entry, with the old and new name of the split one
KEEP_DAYS = 14
FORGET_EVERY_SECONDS = 3600.0
_last_forget = float("-inf")
# How a row of each table is found again; the others have an ``id``.
KEYS = {
    "entity_alias": ("entity_type", "normalized_name"),
    "party": ("identity_key",),
    "person_role_map": ("person_entity_id",),
    "process_event_object": (
        "event_id", "scope_key", "object_type", "object_key", "qualifier",
    ),
}
UUID_KEYS = {"id", "event_id", "person_entity_id"}
# Rows that name a person and the one document they come from.
BY_DOCUMENT = (
    ("decision_record", "decider_person_entity_id"),
    ("process_event", "actor_person_entity_id"),
    ("commitment", "owner_entity_id"),
)
# References the admin's merge does not move.
MORE_REFERENCES = (
    ("commitment", "owner_entity_id"),
    ("metric_def", "entity_id"),
    ("party", "person_entity_id"),
)
LISTS = (("flow_step", "observed_person_entity_ids"), ("open_question", "entity_ids"))


def _key_sql(table: str) -> str:
    keys = KEYS.get(table, ("id",))
    return "jsonb_build_object(" + ", ".join(f"'{k}', t.{k}" for k in keys) + ")"


def _move(
    conn: Any, job_id: str, table: str, column: str, old: str, new: str,
    where: str = "", params: tuple[Any, ...] = (),
) -> int:
    """Point rows from one entry to another, and keep which ones."""
    return conn.execute(
        f"WITH moved AS (UPDATE cmap.{table} t SET {column} = %s "  # noqa: S608
        f"WHERE t.{column} = %s {where} RETURNING {_key_sql(table)} AS k) "
        "INSERT INTO cmap.entity_repair "
        "(job_id, table_name, column_name, row_key, from_id, to_id) "
        "SELECT %s, %s, %s, k, %s, %s FROM moved",
        (new, old, *params, job_id, table, column, old, new),
    ).rowcount


def _keep(conn: Any, job_id: str, table: str, column: str, of: str, old: str, new: str) -> None:
    """Keep the rows of ``of`` as they are now."""
    conn.execute(
        "INSERT INTO cmap.entity_repair (job_id, table_name, from_id, to_id, old_row) "
        f"SELECT %s, %s, %s, %s, to_jsonb(t) FROM cmap.{table} t WHERE t.{column} = %s",  # noqa: S608
        (job_id, table, old, new, of),
    )


def _forget_description(conn: Any, entity_id: str) -> None:
    conn.execute(
        "UPDATE cmap.entity SET description = NULL, described_at_count = 0, "
        "rewrite_sources = NULL WHERE id = %s AND (description IS NOT NULL "
        "OR described_at_count > 0 OR rewrite_sources IS NOT NULL)",
        (entity_id,),
    )
    conn.execute(
        "DELETE FROM cmap.translation WHERE kind = 'entity' AND ref_id = %s", (entity_id,)
    )


def _close_if_empty(conn: Any, entity_id: str) -> None:
    """An entry without mentions counts none and waits for no description."""
    conn.execute(
        "UPDATE cmap.entity e SET mention_count = 0, source_count = 0, "
        "described_at_count = NULL WHERE e.id = %s "
        "AND NOT EXISTS (SELECT 1 FROM cmap.mention m WHERE m.entity_id = e.id)",
        (entity_id,),
    )


def join(conn: Any, job_id: str, old: str, new: str) -> str | None:
    """Make ``old`` part of ``new``. Returns why not, if it may not be done."""
    from brain.api.entities import (
        _ENTITY_REF_COLUMNS,
        QUESTION_LIST_MOVES,
        _check_merge_references,
        _repoint_references,
    )
    from brain.resolve.repair import _apart
    from brain.resolve.resolve import mark_for_recount

    types = conn.execute(
        "SELECT entity_type FROM cmap.entity WHERE id = ANY(%s::uuid[])", ([old, new],)
    ).fetchall()
    if len(types) < 2 or types[0] != types[1]:
        return "gone_or_changed"
    reason = _apart(conn, load_corrections(conn), [old, new])
    if reason:
        return reason
    try:
        _check_merge_references(conn, old, new, True)
    except HTTPException:
        return "two_process_flows"
    conn.commit()
    batch = (
        "AND t.id IN (SELECT id FROM cmap.mention WHERE entity_id = %s LIMIT %s)"
    )
    while True:
        lock_entity_writes(conn)
        moved = _move(conn, job_id, "mention", "entity_id", old, new, batch, (old, BATCH))
        if moved < BATCH:
            break  # the rest goes in the same transaction, so nothing new comes in between
        _forget_description(conn, old)
        mark_for_recount(conn, {old, new})
        conn.commit()
    _move(conn, job_id, "entity_alias", "entity_id", old, new)
    for table, column in MORE_REFERENCES:
        _move(conn, job_id, table, column, old, new)
    for table, column in _ENTITY_REF_COLUMNS:
        conn.execute(
            "INSERT INTO cmap.entity_repair "
            "(job_id, table_name, column_name, row_key, from_id, to_id) "
            f"SELECT %s, %s, %s, {_key_sql(table)}, %s, %s "  # noqa: S608
            f"FROM cmap.{table} t WHERE t.{column} = %s",
            (job_id, table, column, old, new, old),
        )
    for table, column in LISTS:
        follows = QUESTION_LIST_MOVES if table == "open_question" else "true"
        conn.execute(
            "INSERT INTO cmap.entity_repair "
            "(job_id, table_name, column_name, row_key, from_id, to_id, old_row) "
            f"SELECT %s, %s, %s, {_key_sql(table)}, %s, %s, to_jsonb(t.{column}) "  # noqa: S608
            f"FROM cmap.{table} t WHERE {follows} AND %s::uuid = ANY(t.{column})",
            (job_id, table, column, old, new, old),
        )
    for table, column in (
        ("entity_function", "entity_id"), ("person_role_map", "person_entity_id"),
    ):
        for of in (old, new):
            _keep(conn, job_id, table, column, of, old, new)
    _keep(conn, job_id, "resolve_decision", "candidate_entity_id", old, old, new)
    conn.execute(
        "INSERT INTO cmap.entity_repair (job_id, table_name, from_id, to_id, old_row) "
        "SELECT %s, 'entity', %s, %s, to_jsonb(t) - 'description' - 'rewrite_sources' "
        "- 'fts_simple' FROM cmap.entity t WHERE t.id = %s",
        (job_id, old, new, old),
    )
    _repoint_references(conn, old, new)
    # DISTINCT can reorder a flow's people. Keep the exact list the join wrote.
    for table, column in LISTS:
        conn.execute(
            "UPDATE cmap.entity_repair l SET row_key = l.row_key || "
            f"jsonb_build_object('after', t.{column}) FROM cmap.{table} t "  # noqa: S608
            "WHERE l.job_id = %s AND l.from_id = %s AND l.to_id = %s "
            "AND l.table_name = %s AND l.column_name = %s AND t.id = (l.row_key->>'id')::uuid",
            (job_id, old, new, table, column),
        )
    invalidate_function_counts(conn, old)
    conn.execute("DELETE FROM cmap.translation WHERE kind = 'entity' AND ref_id = %s", (old,))
    conn.execute("DELETE FROM cmap.entity WHERE id = %s", (old,))
    mark_for_recount(conn, {new})
    conn.commit()
    return None


def move_first_name(
    conn: Any, job_id: str, owner: str, person: str, moved: list[tuple[str, str]]
) -> int:
    """Give one person the mentions of their first name that ``owner`` held."""
    from brain.resolve.resolve import mark_for_recount

    done = 0
    for start in range(0, len(moved), BATCH):
        part = moved[start : start + BATCH]
        lock_entity_writes(conn)
        done += _move(
            conn, job_id, "mention", "entity_id", owner, person,
            "AND t.id = ANY(%s::uuid[])", ([mention for mention, _ in part],),
        )
        for table, column in BY_DOCUMENT:
            _move(
                conn, job_id, table, column, owner, person,
                "AND t.source_id = ANY(%s::uuid[])", (sorted({doc for _, doc in part}),),
            )
        _forget_description(conn, owner)
        mark_for_recount(conn, {owner, person})
        conn.commit()
    _close_if_empty(conn, owner)
    conn.commit()
    return done


def _split_id(job_id: str, entry: str, name: str) -> str:
    return str(uuid.uuid5(uuid.UUID(job_id), f"{entry} {name}"))


def _check_spellings(conn: Any, entry: str, new: str, spellings: list[str]) -> None:
    # A stopped job may already have moved some or all mentions to its own destination.
    found = conn.execute(
        "SELECT DISTINCT normalized_name FROM cmap.mention "
        "WHERE entity_id IN (%s, %s) AND normalized_name = ANY(%s)",
        (entry, new, spellings),
    ).fetchall()
    if len(found) != len(spellings):
        raise ValueError("a requested spelling has no matching mention")


def split(
    conn: Any, job_id: str, entry: str, keeps: str, parts: list[tuple[str, list[str]]]
) -> dict[str, int] | None:
    """Give the things ``entry`` wrongly holds their own entries, by spelling.

    Returns the mentions each new entry got, or None when the entry is gone. A
    stopped job goes on: its new entries have the same ids again.

    Relations hang on the mentions and go with them. Departments, relation facts,
    counts and the graph are worked out again from the mentions. A decision goes
    to the entry its own subject names; one that names several things stays.
    """
    from brain.resolve.resolve import mark_for_recount

    given: dict[str, int] = {}
    for name, spellings in parts:
        new = _split_id(job_id, entry, name)
        lock_entity_writes(conn)
        row = conn.execute(
            "SELECT entity_type, canonical_name FROM cmap.entity WHERE id = %s", (entry,)
        ).fetchone()
        if row is None:
            conn.commit()
            return None
        # Earlier batches released the lock, so check again before creating the entry.
        _check_spellings(conn, entry, new, spellings)
        made = conn.execute(
            "INSERT INTO cmap.entity (id, entity_type, canonical_name, embedding) "
            "VALUES (%s, %s, %s, (SELECT embedding FROM cmap.mention WHERE entity_id = %s "
            "AND normalized_name = ANY(%s) AND embedding IS NOT NULL LIMIT 1)) "
            "ON CONFLICT (id) DO NOTHING",
            (new, row[0], name, entry, spellings),
        ).rowcount
        if made:
            conn.execute(
                "INSERT INTO cmap.entity_repair (job_id, table_name, from_id, to_id, old_row) "
                "VALUES (%s, %s, %s, %s, %s)",
                (job_id, SPLIT, entry, new, Json({"old": row[1], "new": keeps})),
            )
            conn.execute(
                "UPDATE cmap.entity SET canonical_name = %s WHERE id = %s", (keeps, entry)
            )
            # First, so that a mention resolved between two batches goes right.
            _move(
                conn, job_id, "entity_alias", "entity_id", entry, new,
                "AND t.entity_type = %s AND t.normalized_name = ANY(%s)", (row[0], spellings),
            )
            about = [
                decision
                for decision, subject in conn.execute(
                    "SELECT id::text, subject_text FROM cmap.decision_record "
                    "WHERE subject_entity_id = %s",
                    (entry,),
                ).fetchall()
                if normalize_name(subject or "", row[0]) in spellings
            ]
            _move(
                conn, job_id, "decision_record", "subject_entity_id", entry, new,
                "AND t.id = ANY(%s::uuid[])", (about,),
            )
        given[new] = 0
        while True:
            moved = _move(
                conn, job_id, "mention", "entity_id", entry, new,
                "AND t.id IN (SELECT id FROM cmap.mention WHERE entity_id = %s "
                "AND normalized_name = ANY(%s) LIMIT %s)", (entry, spellings, BATCH),
            )
            given[new] += moved
            _forget_description(conn, entry)
            mark_for_recount(conn, {entry, new})
            conn.commit()
            if moved < BATCH:
                break
            lock_entity_writes(conn)
    return given


def _undo_split_names(conn: Any, of: str) -> set[str]:
    """Give split entries their old name back. Returns the entries the split made."""
    made = conn.execute(
        "DELETE FROM cmap.entity_repair WHERE job_id = %s AND table_name = %s "
        "RETURNING id, from_id::text, to_id::text, old_row",
        (of, SPLIT),
    ).fetchall()
    # Newest first; a name changed since then, by a person or the describer, stays.
    for _, entry, _, names in sorted(made, reverse=True, key=lambda row: row[0]):
        conn.execute(
            "UPDATE cmap.entity SET canonical_name = %s WHERE id = %s AND canonical_name = %s",
            (names["old"], entry, names["new"]),
        )
    return {row[2] for row in made}


def _put_rows_back(conn: Any, table: str, rows: list[Any]) -> None:
    columns = ", ".join(
        row[0]
        for row in conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = 'cmap' "
            "AND table_name = %s AND is_generated = 'NEVER' ORDER BY ordinal_position",
            (table,),
        ).fetchall()
    )
    # A mention deleted since then takes its decision with it.
    still = (
        " WHERE EXISTS (SELECT 1 FROM cmap.mention m WHERE m.id = r.mention_id)"
        if table == "resolve_decision"
        else ""
    )
    for start in range(0, len(rows), BATCH):
        conn.execute(
            f"INSERT INTO cmap.{table} ({columns}) SELECT {columns} "  # noqa: S608
            f"FROM jsonb_populate_recordset(NULL::cmap.{table}, %s::jsonb) r{still} "
            "ON CONFLICT DO NOTHING",
            (Json(rows[start : start + BATCH]),),
        )


def _undo_assignments(
    conn: Any, table: str, column: str, old: str, new: str, kept: list[Any]
) -> None:
    """Give both entries their functions or role back, as they were before the join.

    A row that is worked out again by itself (a new weight or role) goes back
    too. Only what an administrator set or removed since then stays.
    """
    def said(row: Any) -> tuple[Any, ...] | None:
        return row and (row["origin"], row.get("weight"), row.get("role_entity_id"))

    def by_function(rows: list[Any]) -> dict[Any, Any]:
        return {row.get("function_id"): row for row in rows}

    source = by_function([row for row in kept if row[column] == old])
    _put_rows_back(conn, table, list(source.values()))
    if not conn.execute("SELECT 1 FROM cmap.entity WHERE id = %s", (new,)).fetchone():
        return  # deleted since then
    before = by_function([row for row in kept if row[column] == new])
    now = by_function([
        row[0]
        for row in conn.execute(
            f"SELECT to_jsonb(t) FROM cmap.{table} t WHERE {column} = %s", (new,)  # noqa: S608
        ).fetchall()
    ])
    rank = ("auto", "extracted", "directory", "admin")
    restore = []
    for function in source.keys() | before.keys():
        joined, own = source.get(function), before.get(function)
        if own and (not joined or rank.index(own["origin"]) >= rank.index(joined["origin"])):
            joined = own
        here = now.get(function)
        by_admin = "admin" in {row["origin"] for row in (joined, here) if row}
        if by_admin and said(here) != said(joined):
            continue
        conn.execute(
            f"DELETE FROM cmap.{table} WHERE {column} = %s"  # noqa: S608
            + (" AND function_id = %s" if function else ""),
            (new, function) if function else (new,),
        )
        if own:
            restore.append(own)
    _put_rows_back(conn, table, restore)


def _undo_join(conn: Any, job_id: str, old: str, new: str) -> None:
    """Bring a joined entry back, with everything but its mentions."""
    kept: dict[str, list[Any]] = {}
    for table, row in conn.execute(
        "DELETE FROM cmap.entity_repair WHERE job_id = %s AND from_id = %s AND to_id = %s "
        "AND column_name = '' RETURNING table_name, old_row",
        (job_id, old, new),
    ).fetchall():
        kept.setdefault(table, []).append(row)
    entity = kept.pop("entity")
    for row in entity:
        # The describer writes the description again.
        row["described_at_count"] = 0 if row["described_at_count"] is not None else None
    _put_rows_back(conn, "entity", entity)
    for table, column in (
        ("entity_function", "entity_id"), ("person_role_map", "person_entity_id"),
    ):
        _undo_assignments(conn, table, column, old, new, kept.pop(table, []))
    for table, rows in kept.items():
        _put_rows_back(conn, table, rows)
    invalidate_function_counts(conn, old)
    invalidate_function_counts(conn, new)
    for log_id, table, column, key, value in conn.execute(
        "SELECT id, table_name, column_name, row_key, old_row FROM cmap.entity_repair "
        "WHERE job_id = %s AND from_id = %s AND to_id = %s AND old_row IS NOT NULL",
        (job_id, old, new),
    ).fetchall():
        conn.execute(
            f"UPDATE cmap.{table} SET {column} = %s::uuid[] WHERE id = %s "  # noqa: S608
            f"AND to_jsonb({column}) = %s::jsonb",
            (value, key["id"], Json(key.get("after"))),
        )
        conn.execute("DELETE FROM cmap.entity_repair WHERE id = %s", (log_id,))


def undo(conn: Any, of: str) -> int:
    """Put back what job ``of`` changed, unless it was changed again since."""
    from brain.resolve.resolve import mark_for_recount

    lock_entity_writes(conn)
    for old, new in conn.execute(
        "SELECT from_id::text, to_id::text FROM cmap.entity_repair "
        "WHERE job_id = %s AND table_name = 'entity' ORDER BY id DESC",
        (of,),
    ).fetchall():
        _undo_join(conn, of, old, new)
    conn.commit()
    back = put_numbers_back(conn, of)
    while True:
        lock_entity_writes(conn)
        rows = conn.execute(
            "SELECT id, table_name, column_name, from_id::text, to_id::text "
            "FROM cmap.entity_repair WHERE job_id = %s AND table_name <> %s "
            "ORDER BY id DESC LIMIT %s",
            (of, SPLIT, BATCH),
        ).fetchall()
        if not rows:
            break
        ids = [row[0] for row in rows]
        for table, column in {(row[1], row[2]) for row in rows}:
            match = " AND ".join(
                f"t.{k} = (l.row_key->>'{k}')" + ("::uuid" if k in UUID_KEYS else "")
                for k in KEYS.get(table, ("id",))
            )
            done = conn.execute(
                f"UPDATE cmap.{table} t SET {column} = l.from_id "  # noqa: S608
                "FROM cmap.entity_repair l WHERE l.id = ANY(%s) AND l.table_name = %s "
                f"AND l.column_name = %s AND {match} AND t.{column} = l.to_id "
                "AND EXISTS (SELECT 1 FROM cmap.entity e WHERE e.id = l.from_id)",
                (ids, table, column),
            ).rowcount
            back += done if table == "mention" else 0
        for person in {row[4] for row in rows}:
            _forget_description(conn, person)
        touched = {row[3] for row in rows} | {row[4] for row in rows}
        mark_for_recount(conn, touched)
        conn.execute("DELETE FROM cmap.entity_repair WHERE id = ANY(%s)", (ids,))
        conn.commit()
    lock_entity_writes(conn)
    made = _undo_split_names(conn, of)
    if made:
        from brain.read.cleanup import drop_orphaned

        drop_orphaned(conn, made)  # one that got other mentions since then stays
    conn.commit()
    return back


def _wanted(ids: set[str], payload: dict[str, Any]) -> bool:
    only = set(payload.get("only") or ())
    return not ids & set(payload.get("leave_out") or ()) and (not only or bool(ids & only))


def _join_step(conn: Any, job_id: str, payload: dict[str, Any], report: Any) -> dict[str, Any]:
    if "pairs" in payload:
        pairs = [(str(old), str(new)) for old, new in payload["pairs"]]
        if {old for old, _ in pairs} & {new for _, new in pairs}:
            raise ValueError("an entry cannot both go and stay")
    else:
        pairs = [
            (entry["id"], group["entries"][0]["id"])
            for group in report["same_name"]["sample"]
            for entry in group["entries"][1:]
        ]
    pairs = [pair for pair in pairs if _wanted(set(pair), payload)]
    here = {
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT from_id::text FROM cmap.entity_repair WHERE job_id = %s", (job_id,)
        ).fetchall()
    }
    there = {
        row[0]
        for row in conn.execute(
            "SELECT id::text FROM cmap.entity WHERE id = ANY(%s::uuid[])",
            ([old for old, _ in pairs],),
        ).fetchall()
    }
    conn.commit()
    todo = [pair for pair in pairs if pair[0] in here | there]
    limit = int(payload.get("limit") or DEFAULT_LIMIT)
    refused: dict[str, str] = {}
    for old, new in todo[:limit]:
        if old not in there:
            continue  # joined before this job was stopped
        reason = join(conn, job_id, old, new)
        if reason:
            refused[old] = reason
    return {"joined": len(todo[:limit]) - len(refused), "refused": refused,
            "left": len(todo[limit:])}


def _split_step(conn: Any, job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    splits = sorted(payload["splits"], key=lambda one: str(one[0]))
    if len({entry for entry, _, _ in splits}) != len(splits):
        raise ValueError("an entry is named twice")
    for _, _, parts in splits:
        if len({name for name, _ in parts}) != len(parts):
            raise ValueError("two new entries have the same name")
        spellings = [spelling for _, group in parts for spelling in group]
        if not all(group for _, group in parts) or len(set(spellings)) != len(spellings):
            raise ValueError("a new entry has no spelling, or two have the same one")
    after = str(payload.get("after") or "")
    todo = [one for one in splits if str(one[0]) > after]
    limit = int(payload.get("limit") or DEFAULT_LIMIT)
    # Check the whole page before the first batch commits. Missing entries stay in gone.
    for entry, _, parts in todo[:limit]:
        if conn.execute("SELECT 1 FROM cmap.entity WHERE id = %s", (entry,)).fetchone():
            for name, group in parts:
                _check_spellings(conn, str(entry), _split_id(job_id, str(entry), name), group)
    moved: dict[str, dict[str, int]] = {}
    gone: list[str] = []
    for entry, keeps, parts in todo[:limit]:
        given = split(conn, job_id, str(entry), keeps, [(name, list(g)) for name, g in parts])
        if given is None:
            gone.append(str(entry))
        else:
            moved[str(entry)] = given
        after = str(entry)
    return {"split": moved, "gone": gone, "last_entry": after, "left": len(todo[limit:])}


def _move_step(conn: Any, job_id: str, payload: dict[str, Any], report: Any) -> dict[str, Any]:
    from brain.resolve.repair import MAX_SECONDS, first_name_moves

    # A person left out stays in the names, so a document naming two is still unclear.
    approved = {
        (m["name"], m["held_by_id"], person["id"])
        for m in report["first_name"]["sample"]
        for person in m["to"]
        if _wanted({person["id"]}, payload) and _wanted_holder(m["held_by_id"], payload)
    }
    names = sorted({name for name, _, _ in approved if name > (payload.get("after") or "")})
    limit = int(payload.get("limit") or DEFAULT_LIMIT)
    same = {
        entry["id"]: group["entries"][0]["id"]
        for group in report["same_name"]["sample"]
        for entry in group["entries"][1:]
    }
    deadline = time.monotonic() + MAX_SECONDS
    done: dict[str, int] = {}
    last = payload.get("after") or ""
    for name in names[:limit]:
        if time.monotonic() > deadline:
            break
        found, stats = first_name_moves(conn, same, deadline, only=name)
        if stats["names_checked"] == 0:
            logger.warning("a first name could not be read again and stays as it is")
        for one in found:
            for person, moved in one["moved"].items():
                if (name, one["held_by"], person) in approved:
                    count = move_first_name(conn, job_id, one["held_by"], person, moved)
                    done[person] = done.get(person, 0) + count
        last = name
    return {"moved": done, "last_name": last, "left": len([n for n in names if n > last])}


def _wanted_holder(holder: str, payload: dict[str, Any]) -> bool:
    return holder not in set(payload.get("leave_out") or ())


def _check_complete(step: str, report: Any) -> None:
    """Stop when the report lists fewer pairs than it counted: its lists are cut."""
    same = report["same_name"]
    listed = sum(len(group["entries"]) - 1 for group in same["sample"])
    counted = same["entries_to_fold_in"]
    if listed == counted and step == "move":
        first = report["first_name"]
        listed = sum(p["mentions"] for name in first["sample"] for p in name["to"])
        counted = first["moves"]
    if listed != counted:
        raise ValueError(f"the count report lists {listed} of {counted}; count again")


def forget_old_repairs() -> int:
    """Remove what is kept to undo jobs that began more than ``KEEP_DAYS`` days ago.

    Whole jobs only, so no job is left half undoable. Looks once an hour.
    """
    global _last_forget
    now = time.monotonic()
    if now - _last_forget < FORGET_EVERY_SECONDS:
        return 0
    with get_pool().connection() as conn:
        gone = conn.execute(
            "DELETE FROM cmap.entity_repair WHERE job_id IN (SELECT job_id "
            "FROM cmap.entity_repair WHERE at < now() - make_interval(days => %s))",
            (KEEP_DAYS,),
        ).rowcount
        conn.commit()
    _last_forget = now
    return gone


def handle_step(job: dict[str, Any]) -> None:
    """Carry out one step and keep what it did with the job."""
    payload = job["payload"]
    job_id, step = str(job["id"]), payload["step"]
    with get_pool().connection() as conn:
        if step == "undo":
            result: dict[str, Any] = {"put_back": undo(conn, str(payload["of"]))}
        elif step == "accept":
            result = {
                "forgotten": conn.execute(
                    "DELETE FROM cmap.entity_repair WHERE job_id = %s", (payload["of"],)
                ).rowcount
            }
        elif step == "numbers":
            result = clean_numbers(conn, job_id, payload)
        elif step == "split":
            result = _split_step(conn, job_id, payload)
        elif step == "join" and "pairs" in payload:
            result = _join_step(conn, job_id, payload, None)
        elif step in ("join", "move"):
            row = conn.execute(
                "SELECT payload->'report' FROM cmap.job WHERE id = %s", (payload["report"],)
            ).fetchone()
            conn.commit()
            if row is None or not row[0]:
                raise ValueError("the named count job has no report")
            _check_complete(step, row[0])
            run = _join_step if step == "join" else _move_step
            result = run(conn, job_id, payload, row[0])
        else:
            raise ValueError(f"unknown repair step {step!r}")
        conn.execute(
            "UPDATE cmap.job SET payload = jsonb_set(payload, '{result}', %s::jsonb) "
            "WHERE id = %s",
            (Json(result), job_id),
        )
        conn.commit()
    if step != "accept" and result.get("applied") is not False:
        from brain.api.entities import _enqueue_project

        _enqueue_project()
    logger.info("name repair step %s done", step)
