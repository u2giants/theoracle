"""Count names that linking joined or parted wrongly (#520 G3). Changes nothing.

Linking decides once per name, so two mistakes stay for good:

* one thing under two entries that show the same name, because the describer
  later gave both the name in full (two entries "Emma Li");
* a bare first name that went to the first person found with it, although
  several share it: every later "Amy" follows, also in a message that names
  another Amy in full. That message says whom it means.

Queued by hand as a ``resolve`` job ``{"mode": "count_repairs"}``, so it never runs
beside linking. The report, with names, is kept with the job, never in the log.
No model is called.
"""

from __future__ import annotations

import logging
import time
from collections import Counter, defaultdict
from typing import Any

import psycopg
from psycopg.types.json import Json

from brain.corrections import entity_key_sets, load_corrections
from brain.db import get_pool
from brain.extract.normalize import normalize_name
from brain.intake.clickup_projection import EMPLOYEE_ALIAS_SOURCE

logger = logging.getLogger(__name__)

MODE = "count_repairs"
# For the other types an equal name is no proof: two steps "Approval" or two files
# "Order.xlsx" are different things.
SAME_NAME_TYPES = (
    "Customer", "Department", "Licensor", "Person", "Process", "Role", "System", "Vendor",
)
SOURCES_PER_READ = 200
MAX_SECONDS = 15 * 60
SAMPLE = 200


def _one_word(name: str) -> bool:
    return len(name.split()) == 1


def same_name_groups(conn: Any) -> tuple[list[dict[str, Any]], Counter[str]]:
    """Entries of one type that show the same name, largest first in each group."""
    from brain.resolve.resolve import compact_name

    corrections = load_corrections(conn)
    groups: list[dict[str, Any]] = []
    skipped: Counter[str] = Counter()
    for entity_type in SAME_NAME_TYPES:
        by_name: dict[str, list[tuple[str, str, int]]] = defaultdict(list)
        for entity_id, name, mentions in conn.execute(
            "SELECT id::text, canonical_name, mention_count FROM cmap.entity "
            "WHERE entity_type = %s",
            (entity_type,),
        ).fetchall():
            # "[withheld: private]" stands for different names.
            if not name or name.startswith("[withheld"):
                continue
            if entity_type == "Person" and _one_word(normalize_name(name, "Person")):
                continue
            compact = compact_name(name)
            if len(compact) >= 3:
                by_name[compact].append((entity_id, name, mentions or 0))
        conn.commit()
        for entries in by_name.values():
            if len(entries) < 2:
                continue
            entries.sort(key=lambda entry: (-entry[2], entry[0]))
            ids = [entry[0] for entry in entries]
            reason = _apart(conn, corrections, ids)
            if reason:
                skipped[reason] += 1
                continue
            groups.append(
                {
                    "type": entity_type,
                    "name": entries[0][1],
                    "entries": [{"id": i, "mentions": count} for i, _name, count in entries],
                }
            )
    return groups, skipped


def _apart(conn: Any, corrections: Any, ids: list[str]) -> str | None:
    """Why these entries must not become one, if there is a reason."""
    staff = conn.execute(
        "SELECT count(DISTINCT entity_id) FROM cmap.entity_alias "
        "WHERE entity_id = ANY(%s::uuid[]) AND source = %s",
        (ids, EMPLOYEE_ALIAS_SOURCE),
    ).fetchone()[0]
    if staff > 1:
        return "two_staff_records"
    flows = conn.execute(
        "SELECT count(DISTINCT process_entity_id) FROM cmap.process_flow "
        "WHERE process_entity_id = ANY(%s::uuid[])",
        (ids,),
    ).fetchone()[0]
    if flows > 1:
        return "two_process_flows"
    keys = entity_key_sets(conn, ids)
    names = set().union(*keys.values()) if keys else set()
    refused = any(
        corr.action in {"reject", "split"} and pair <= names
        for pair, corr in corrections.pairs.items()
    )
    return "kept_apart_by_an_admin" if refused else None


def _moves_of(
    conn: Any, name: str, owner: str, others: list[str], same: dict[str, str]
) -> tuple[Counter[str], dict[str, str], int]:
    """One first name: mentions per person they belong to, an example of each, unclear ones."""
    # The others are the rarer ones; the holder may have 90,000 mentions.
    sources = [
        str(row[0])
        for row in conn.execute(
            "SELECT DISTINCT c.source_id FROM cmap.mention m "
            "JOIN cmap.chunk c ON c.id = m.chunk_id "
            "WHERE m.entity_id = ANY(%s::uuid[]) AND starts_with(m.normalized_name, %s)",
            (others, name + " "),
        ).fetchall()
    ]
    conn.commit()
    to: Counter[str] = Counter()
    several = 0
    example: dict[str, str] = {}
    for start in range(0, len(sources), SOURCES_PER_READ):
        rows = conn.execute(
            "SELECT c.source_id::text, m.id::text, m.entity_id::text, m.normalized_name "
            "FROM cmap.chunk c JOIN cmap.mention m ON m.chunk_id = c.id "
            "WHERE c.source_id = ANY(%s::uuid[]) AND m.entity_type = 'Person' "
            "AND m.entity_id IS NOT NULL "
            "AND (m.normalized_name = %s OR starts_with(m.normalized_name, %s))",
            (sources[start : start + SOURCES_PER_READ], name, name + " "),
        ).fetchall()
        conn.commit()
        named: dict[str, set[str]] = defaultdict(set)
        bare: dict[str, list[str]] = defaultdict(list)
        for source_id, mention_id, entity_id, surface in rows:
            person = same.get(entity_id, entity_id)
            if surface != name:
                named[source_id].add(person)
            elif person == owner:
                bare[source_id].append(mention_id)
        for source_id, mentions in bare.items():
            people = named[source_id]
            if owner in people:
                continue
            if len(people) > 1:
                several += len(mentions)
            elif people:
                person = next(iter(people))
                to[person] += len(mentions)
                example.setdefault(person, mentions[0])
    return to, example, several


def first_name_moves(
    conn: Any, same: dict[str, str], deadline: float
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Bare first names held by one person in documents that name another in full.

    ``same`` maps a double entry to the one it belongs to, so two entries of one
    person never count as two people.
    """
    holder: dict[str, str] = {}
    full: dict[str, set[str]] = defaultdict(set)
    for name, entity_id in conn.execute(
        "SELECT normalized_name, entity_id::text FROM cmap.entity_alias "
        "WHERE entity_type = 'Person'"
    ).fetchall():
        if _one_word(name):
            holder[name] = entity_id
        elif name.split():
            full[name.split()[0]].add(entity_id)
    conn.commit()
    stats = {"names_checked": 0, "names_left": 0, "moves": 0, "several_named": 0}
    found: list[dict[str, Any]] = []
    for name, held_by in sorted(holder.items()):
        owner = same.get(held_by, held_by)
        others = sorted(e for e in full.get(name, ()) if same.get(e, e) != owner)
        if not others:
            continue
        if time.monotonic() > deadline:
            stats["names_left"] += 1
            continue
        try:
            to, example, several = _moves_of(conn, name, owner, others, same)
        except psycopg.errors.QueryCanceled:
            conn.rollback()
            stats["names_left"] += 1
            continue
        stats["names_checked"] += 1
        stats["several_named"] += several
        if to:
            stats["moves"] += to.total()
            found.append({"name": name, "held_by": owner, "to": to, "example": example})
    return found, stats


def count_repairs() -> dict[str, Any]:
    """What a repair would join and move, with samples to judge it by."""
    with get_pool().connection() as conn:
        groups, skipped = same_name_groups(conn)
        same = {
            entry["id"]: group["entries"][0]["id"]
            for group in groups
            for entry in group["entries"][1:]
        }
        moves, stats = first_name_moves(conn, same, time.monotonic() + MAX_SECONDS)
        ids = {m["held_by"] for m in moves} | {person for m in moves for person in m["to"]}
        names: dict[str, str] = dict(
            conn.execute(
                "SELECT id::text, canonical_name FROM cmap.entity WHERE id = ANY(%s::uuid[])",
                (sorted(ids),),
            ).fetchall()
        )
        conn.commit()
    groups.sort(key=lambda g: -sum(e["mentions"] for e in g["entries"][1:]))
    moves.sort(key=lambda m: -m["to"].total())
    return {
        "same_name": {
            "groups": len(groups),
            "entries_to_fold_in": len(same),
            "mentions_to_move": sum(
                e["mentions"] for g in groups for e in g["entries"][1:]
            ),
            "by_type": dict(Counter(g["type"] for g in groups)),
            "kept_apart": dict(skipped),
            "sample": groups[:SAMPLE],
        },
        "first_name": {
            **stats,
            "names_with_moves": len(moves),
            "sample": [
                {
                    "name": m["name"],
                    "held_by": names.get(m["held_by"]),
                    "to": [
                        {
                            "person": names.get(person),
                            "mentions": count,
                            "example_mention": m["example"][person],
                        }
                        for person, count in m["to"].most_common(5)
                    ],
                }
                for m in moves[:SAMPLE]
            ],
        },
    }


def handle_count_repairs(job: dict[str, Any]) -> None:
    """Keep the report with the job."""
    report = count_repairs()
    with get_pool().connection() as conn:
        conn.execute(
            "UPDATE cmap.job SET payload = jsonb_set(payload, '{report}', %s::jsonb) "
            "WHERE id = %s",
            (Json(report), job["id"]),
        )
        conn.commit()
    logger.info(
        "name repairs counted: %s names under several entries, %s first names to move",
        report["same_name"]["groups"], report["first_name"]["moves"],
    )
