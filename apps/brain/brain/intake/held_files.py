"""Email files too long for the paid map step, held until a person releases them (#2047).

Owner ruling Q151 (2026-12-25): the files of the emails from October 24 to November 23, 2026
may be read for at most $25. One workbook of thousands of passages can cost that by itself,
so a file of that month with over ``MAX_PASSAGES`` passages is stored, checked for private
papers and searchable like any other, and only the map step waits. Every job that starts
that step meets the hold, so a catch-up or a retry cannot pass it. Other mail is unchanged.

Run inside the brain container:

    python -m brain.intake.held_files                 the number of held files and their ids
    python -m brain.intake.held_files --release ID    lets one file go on to the map step
    python -m brain.intake.held_files --pass ID       a person found no pay in it: read it
    python -m brain.intake.held_files --sheets ID NAME [NAME ...]
                                                      read only these sheets of a workbook

A second hold comes earlier: rows deep in such a file with names beside amounts that are, or
could be, pay. That file is not searchable until a person has looked at it (Q126, Q157).

``--sheets`` is for a workbook where a person chose whole sheets (#2586): raw data and private
sheets stay out. The chosen sheets still pass the private-paper check, and a workbook closed as
private stays closed after the reading, until a person opens it.
"""

from __future__ import annotations

import argparse
from typing import Any

from psycopg.types.json import Jsonb

from brain.db import MAIN_LANE, get_pool, insert_job, lock_entity_writes
from brain.intake.private_papers import BY_HAND, PASSED, may_hide_pay
from brain.read.cleanup import drop_orphaned, touched_entities

MAX_PASSAGES = 600
SENT_FROM, SENT_BEFORE = "2026-10-24T04:00:00Z", "2026-11-24T05:00:00Z"
HELD = "held: too long for the map step, waiting for a release"  # cmap.source.read_error
MAY_BE_PAY = "held: names beside amounts that may be pay, waiting for a person"
RELEASED = "map_released"  # kept on the file's links to its emails
READ_SHEETS = "read_sheets"  # the same, also when a message is looked at again (visibility.py)

# Every live carrier is an email of that month, and nobody released the file.
_OLD_MAIL_SQL = f"""
SELECT COALESCE(bool_and(l.origin = 'email' AND COALESCE(
    i.sent_at >= '{SENT_FROM}' AND i.sent_at < '{SENT_BEFORE}', false)
    AND NOT l.locator ? '{RELEASED}'), false)
FROM cmap.source_parent_link l
LEFT JOIN cmap.intake_item i ON i.origin = l.origin AND i.external_id = l.parent_id
WHERE l.source_id = %s::uuid AND l.retracted_at IS NULL
"""


def too_long(conn: Any, source_id: str, passages: int) -> bool:
    """Whether the hold covers a file with this many passages."""
    if passages <= MAX_PASSAGES:
        return False
    return bool(conn.execute(_OLD_MAIL_SQL, (source_id,)).fetchone()[0])


def hold_for_pay(source_id: str, papers: list[list[str]], passages: int) -> bool:
    """Hold such a file before it is searchable if any of its rows may state pay.

    The first check shows the model only some places of a long sheet. Passages from an
    earlier reading go; Oracle's copy of the file stays.
    """
    with get_pool().connection() as conn:
        if not too_long(conn, source_id, passages):
            return False
        row = conn.execute(
            "SELECT original_filename, file_check_version FROM cmap.source WHERE id = %s::uuid",
            (source_id,),
        ).fetchone()
    if row is None or row[1] == BY_HAND or not may_hide_pay(papers, row[0] or ""):
        return False
    with get_pool().connection() as conn:
        conn.execute("DELETE FROM cmap.chunk WHERE source_id = %s::uuid", (source_id,))
        conn.execute(
            "UPDATE cmap.source SET read_state = 'skipped', read_error = %s WHERE id = %s::uuid",
            (MAY_BE_PAY, source_id),
        )
        conn.commit()
    return True


def hold(source_id: str) -> bool:
    """End the file's chain before the map step if the hold covers it."""
    with get_pool().connection() as conn:
        row = conn.execute(
            "SELECT count(*) FROM cmap.chunk WHERE source_id = %s::uuid", (source_id,)
        ).fetchone()
        if row is None or not too_long(conn, source_id, row[0]):
            return False
        conn.execute(
            "UPDATE cmap.source SET read_state = 'read', read_error = %s WHERE id = %s::uuid",
            (HELD, source_id),
        )
        conn.commit()
    return True


def held(conn: Any) -> list[tuple[str, int, str]]:
    """Every held file with its number of passages and the reason, the longest first."""
    return conn.execute(
        "SELECT s.id::text, (SELECT count(*) FROM cmap.chunk c WHERE c.source_id = s.id) AS n, "
        "s.read_error FROM cmap.source s WHERE s.read_error = ANY(%s) "
        "AND s.retracted_at IS NULL ORDER BY n DESC, s.id",
        ([HELD, MAY_BE_PAY],),
    ).fetchall()


def release(source_id: str) -> bool:
    """Send one held file to the map step; ``False`` when it is not held."""
    with get_pool().connection() as conn:
        found = conn.execute(
            "UPDATE cmap.source SET read_state = 'extracting', read_error = NULL "
            "WHERE id = %s::uuid AND read_error = %s AND retracted_at IS NULL RETURNING id",
            (source_id, HELD),
        ).fetchone()
        if found is None:
            return False
        conn.execute(
            "UPDATE cmap.source_parent_link SET locator = locator || "
            "jsonb_build_object(%s::text, true) WHERE source_id = %s::uuid",
            (RELEASED, source_id),
        )
        insert_job(conn, "classify_extract", {"source_id": source_id}, lane=MAIN_LANE)
        conn.commit()
    return True


def pass_by_hand(source_id: str) -> bool:
    """Read a file held for pay after a person found none; no later check judges it again."""
    with get_pool().connection() as conn:
        found = conn.execute(
            "UPDATE cmap.source SET read_state = 'queued', read_error = NULL, file_check = %s, "
            "file_check_version = %s, file_check_at = now() WHERE id = %s::uuid "
            "AND read_error = %s AND retracted_at IS NULL RETURNING id",
            (PASSED, BY_HAND, source_id, MAY_BE_PAY),
        ).fetchone()
        if found is None:
            return False
        insert_job(conn, "read_source", {"source_id": source_id}, lane=MAIN_LANE)
        conn.commit()
    return True


def choose_sheets(source_id: str, sheets: list[str]) -> bool:
    """Read a workbook again, only these sheets; ``False`` when it is no attached workbook."""
    if not sheets:
        return False
    with get_pool().connection() as conn:
        touched = touched_entities(conn, source_id)
        if touched:
            lock_entity_writes(conn)  # same lock order as the read pipeline
        found = conn.execute(
            "UPDATE cmap.source SET read_state = 'queued', read_error = NULL "
            "WHERE id = %s::uuid AND kind = 'xlsx' AND provider_item_type = 'attachment' "
            "AND retracted_at IS NULL RETURNING id",
            (source_id,),
        ).fetchone()
        previous = _chosen_sheets(conn, source_id)
        marked = conn.execute(
            "UPDATE cmap.source_parent_link SET locator = locator || "
            "jsonb_build_object(%s::text, %s::jsonb) WHERE source_id = %s::uuid",
            (READ_SHEETS, Jsonb(sheets), source_id),
        ).rowcount
        if found is None or not marked:
            conn.rollback()
            return False
        if previous != set(sheets):
            # Commit the new scope and retire the old passages together, even if
            # the queued read fails. A pass covers only the previous selection.
            conn.execute("DELETE FROM cmap.chunk WHERE source_id = %s::uuid", (source_id,))
            drop_orphaned(conn, touched)
            conn.execute(
                "UPDATE cmap.source SET file_check = NULL, file_check_version = NULL, "
                "file_check_at = NULL WHERE id = %s::uuid AND file_check = %s",
                (source_id, PASSED),
            )
        insert_job(conn, "read_source", {"source_id": source_id}, lane=MAIN_LANE)
        conn.commit()
    return True


def _chosen_sheets(conn: Any, source_id: str) -> set[str] | None:
    rows = conn.execute(
        "SELECT locator->%s::text FROM cmap.source_parent_link "
        "WHERE source_id = %s::uuid AND locator ? %s::text",
        (READ_SHEETS, source_id, READ_SHEETS),
    ).fetchall()
    return {name for row in rows for name in row[0]} if rows else None


def only_chosen_sheets(source_id: str, chunks: list[Any]) -> list[Any]:
    """The passages of the sheets a person chose; all of them when nobody chose."""
    with get_pool().connection() as conn:
        wanted = _chosen_sheets(conn, source_id)
    if wanted is None:
        return chunks
    missing = wanted - {c.locator.get("sheet") for c in chunks}
    if missing:
        raise ValueError(f"{len(missing)} chosen sheet(s) not found in the workbook")
    return [c for c in chunks if c.locator.get("sheet") in wanted]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--release", metavar="ID")
    parser.add_argument("--pass", dest="passed", metavar="ID")
    parser.add_argument("--sheets", nargs="+", metavar=("ID", "NAME"))
    args = parser.parse_args()
    if args.sheets:
        source_id, *names = args.sheets
        if not names:
            parser.error("--sheets needs an id and at least one sheet name")
        print("done" if choose_sheets(source_id, names) else "not an attached workbook")
        return
    if args.release or args.passed:
        done = release(args.release) if args.release else pass_by_hand(args.passed)
        print("done" if done else "not a file held for this")
        return
    with get_pool().connection() as conn:
        rows = held(conn)
    print(f"{len(rows)} held")
    for source_id, passages, why in rows:
        print(f"{source_id} {passages} passages, {why}")


if __name__ == "__main__":
    main()
