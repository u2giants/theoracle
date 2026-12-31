"""Count the names an earlier full reading left in rows today's table rule skips (#2586).

``tables.plan_table`` decides which passages of a long sheet a model reads. Files read
before that rule (#1922) still hold a name for nearly every cell of the skipped passages.
This only counts; it writes nothing. What a later clean-up would keep:

- every passage and its text, so every row stays searchable;
- all names in the first ``KEEP_FIRST`` passages of each sheet: a customs form stood there,
  above a list of 11,000 tariff codes;
- the names the column rule gives (items, orders, customers). ``column_names_missing`` are
  the ones it has not stored yet: that must be 0 before anything is removed;
- every mention of the same name in other passages.

Files that repeat each other share their names, so "only here" is counted over all files
given together: a name in two copies of a list goes only when both copies are cleaned.

Run inside the brain container (no query may take over 30 seconds):

    python -m brain.extract.old_table_names ID [ID ...]
"""

from __future__ import annotations

import argparse
import json
import time
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from brain.db import get_pool
from brain.extract.normalize import normalize_name
from brain.extract.tables import COLUMN_NOTE, plan_table

PIECE = 250  # passages, or names, read together
KEEP_FIRST = 100  # passages at the top of each sheet that a clean-up never touches

_MENTIONS_SQL = """
SELECT m.chunk_id::text, m.entity_id::text, m.entity_type, m.normalized_name,
       starts_with(COALESCE(m.description, ''), %s)
FROM cmap.mention m WHERE m.chunk_id = ANY(%s::uuid[])
"""
_TIED_SQL = """
SELECT (SELECT count(*) FROM cmap.relation WHERE chunk_id = ANY(%(ids)s::uuid[])),
       (SELECT count(*) FROM cmap.process_event WHERE chunk_id = ANY(%(ids)s::uuid[]))
"""
# Stops counting one past what the skipped passages hold: a common name is not read in full.
ONLY_HERE_SQL = """
SELECT e.entity_type, e.id::text FROM unnest(%s::uuid[], %s::int[]) h(id, n)
JOIN cmap.entity e ON e.id = h.id
WHERE (SELECT count(*) FROM (
    SELECT 1 FROM cmap.mention m WHERE m.entity_id = h.id LIMIT h.n + 1) c) <= h.n
"""


def pieces(ids: list[str]) -> Iterator[list[str]]:
    for start in range(0, len(ids), PIECE):
        yield ids[start : start + PIECE]


def to_clean_ids(
    passages: Sequence[tuple[str, str, dict[str, Any] | None]], skip: set[str]
) -> list[str]:
    """The skipped passages below the first ``KEEP_FIRST`` of their sheet, in order."""
    seen: Counter[str] = Counter()
    out: list[str] = []
    for chunk_id, _text, locator in passages:
        sheet = str((locator or {}).get("sheet") or "")
        seen[sheet] += 1
        if chunk_id in skip and seen[sheet] > KEEP_FIRST:
            out.append(chunk_id)
    return out


@dataclass
class Together:
    """What all files counted so far hold between them."""

    held: Counter[str] = field(default_factory=Counter)  # name → its old mentions
    mentions: int = 0
    not_linked: int = 0


def _only_here(conn: Any, held: Counter[str]) -> dict[str, int]:
    """Names, by type, that have no mention but the ones in ``held``."""
    found: Counter[str] = Counter()
    for piece in pieces(sorted(held)):
        found.update(
            row[0]
            for row in conn.execute(
                ONLY_HERE_SQL, (piece, [held[entity_id] for entity_id in piece])
            ).fetchall()
        )
    return dict(found.most_common())


def count_together(conn: Any, together: Together) -> dict[str, Any]:
    only_here = _only_here(conn, together.held)
    return {
        "old_mentions": together.mentions,
        "not_linked_to_a_name": together.not_linked,
        "names": len(together.held),
        "names_only_here": only_here,
        "names_only_here_total": sum(only_here.values()),
    }


def count_old_names(
    conn: Any, source_id: str, together: Together | None = None
) -> dict[str, Any]:
    """What an earlier full reading left in the skipped passages of one file."""
    started = time.monotonic()
    passages = conn.execute(
        "SELECT id::text, text, locator FROM cmap.chunk WHERE source_id = %s ORDER BY ordinal",
        (source_id,),
    ).fetchall()
    plan = plan_table(passages)
    skipped = to_clean_ids(passages, plan.skip)
    cleaned = set(skipped)
    held: Counter[str] = Counter()  # name → its old mentions in skipped passages
    types: Counter[str] = Counter()
    by_rule: set[tuple[str, str]] = set()
    for piece in pieces([passage[0] for passage in passages]):
        for chunk_id, entity_id, kind, name, rule in conn.execute(
            _MENTIONS_SQL, (COLUMN_NOTE, piece)
        ).fetchall():
            if rule:
                by_rule.add((kind, name))
            elif chunk_id in cleaned:
                types[kind] += 1
                held[entity_id or ""] += 1
    not_linked = held.pop("", 0)
    relations = events = 0
    for piece in pieces(skipped):
        tied = conn.execute(_TIED_SQL, {"ids": piece}).fetchone()
        relations, events = relations + tied[0], events + tied[1]
    decisions = conn.execute(
        "SELECT count(*), count(DISTINCT title) FROM cmap.decision_record "
        "WHERE source_id = %s AND chunk_id = ANY(%s::uuid[])",
        (source_id, skipped),
    ).fetchone()
    findings = conn.execute(
        "SELECT count(*) FROM cmap.community c "
        "CROSS JOIN LATERAL jsonb_path_query(c.findings, '$[*]') f "
        "WHERE f->'source_ids' ? %s",
        (source_id,),
    ).fetchone()[0]
    column_names = {
        (key.entity_type, normalize_name(key.name, key.entity_type))
        for key in plan.keys
    }
    only_here = _only_here(conn, held)
    # Last, so a file that fails above adds nothing to the total.
    if together is not None:
        together.held.update(held)
        together.mentions += types.total()
        together.not_linked += not_linked
    return {
        "source_id": source_id,
        "passages": len(passages),
        "skipped": len(plan.skip),
        "to_clean": len(skipped),
        "old_mentions": types.total(),
        "old_mentions_by_type": dict(types.most_common()),
        "not_linked_to_a_name": not_linked,
        "names": len(held),
        "names_only_here": only_here,
        "column_names": len(column_names),
        "column_names_missing": len(column_names - by_rule),
        "relations": relations,
        "process_events": events,
        "decisions": decisions[0],
        "decision_titles": decisions[1],
        # A finding names its files, not its passages, so this is for the whole file.
        "findings_of_the_file": findings,
        "seconds": round(time.monotonic() - started, 1),
    }


def read_only(conn: Any) -> None:
    conn.execute("SET TRANSACTION READ ONLY")
    conn.execute("SET LOCAL statement_timeout = '30s'")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("source_ids", nargs="+", metavar="ID")
    source_ids = list(dict.fromkeys(parser.parse_args().source_ids))
    together = Together()
    counted = 0
    for source_id in source_ids:
        # A connection per file: a long list holds no snapshot open.
        try:
            with get_pool().connection() as conn:
                read_only(conn)
                found = count_old_names(conn, source_id, together)
                conn.rollback()
        except Exception as exc:  # one slow file must not cost the whole count
            print(
                json.dumps({"source_id": source_id, "failed": type(exc).__name__}),
                flush=True,
            )
            continue
        counted += 1
        print(json.dumps(found, ensure_ascii=False), flush=True)
    if len(source_ids) > 1:
        with get_pool().connection() as conn:
            read_only(conn)
            total = count_together(conn, together)
            conn.rollback()
        covers = {"files_counted": counted, "files_failed": len(source_ids) - counted}
        print(json.dumps({**covers, **total}, ensure_ascii=False))


if __name__ == "__main__":
    main()
