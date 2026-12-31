"""Count names that linking joined or parted wrongly (#520 G3). Changes nothing.

Linking decides once per name, so two mistakes stay for good:

* one thing under two entries that show the same name, because the describer
  later gave both the name in full (two entries "Nora Li");
* a bare first name that went to the first person found with it, although
  several share it: every later "Amy" follows, also in a message that names
  another Amy in full. That message says whom it means.

A shown name is written by the describer, so it is no proof alone: an entry counts
only when the names people wrote for it bear it out.

Queued by hand as a ``resolve`` job ``{"mode": "count_repairs"}``, so it never runs
beside linking. One run stops after 15 minutes; ``"after": <last_name>`` goes on. The report, with names, is kept with the job, never in the log.
No model is called.
"""

from __future__ import annotations

import logging
import re
import time
import unicodedata
from collections import Counter, defaultdict
from difflib import SequenceMatcher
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
# The documents that hold a linked person written in one of these ways.
NAMED_IN = (
    "SELECT c.source_id FROM cmap.mention m JOIN cmap.chunk c ON c.id = m.chunk_id "
    "WHERE m.entity_type = 'Person' AND m.normalized_name = ANY(%s) "
    "AND m.entity_id IS NOT NULL"
)


BRACKETS = re.compile(r"\s*[(（][^)）]*[)）]")
SEVERAL = re.compile(r"[,;/&+]|\b(?:and|or|to)\b", re.IGNORECASE)  # "Ann and Bob" is no person
CUSTOMER_CODE = re.compile(r"([a-z]{2,4})\d{2,4}")
# Words that end many company names and tell none apart.
COMPANY_WORDS = frozenset(
    "ag brand co company corp corporation enterpris entertainment group holding inc ip llc "
    "ltd product store worldwide".split()
)


def _one_word(name: str) -> bool:
    return len(name.split()) == 1


def _plain(name: str) -> str:
    """The name without accents: Pérez is Perez."""
    return "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c))


def _alike(a: str, b: str, least: float) -> bool:
    return SequenceMatcher(None, a, b).ratio() >= least


def _shown(name: str, entity_type: str) -> str:
    """A person's title in brackets does not make another person."""
    return BRACKETS.sub("", name) if entity_type == "Person" else name


def borne_out(entity_type: str, name: str, written: list[str]) -> bool:
    """Whether the names people wrote for an entry fit the name it shows."""
    words = _plain(normalize_name(_shown(name, entity_type), entity_type)).split()
    if not words:
        return False
    spelled = [_plain(w) for w in written]
    if entity_type == "Person":
        return _person_borne_out(words[0], words[-1], spelled)
    core = list(words)
    while len(core) > 1 and core[-1] in COMPANY_WORDS:
        core.pop()
    whole, head = "".join(words), "".join(core[:2])
    initials = "".join(word[0] for word in words)
    for alias in spelled:
        compact = alias.replace(" ", "")
        if head in compact or _alike(compact, whole, 0.85):
            return True
        # A customer code starts with the name's first letters or its initials.
        code = CUSTOMER_CODE.fullmatch(compact) if entity_type == "Customer" else None
        if code and (whole.startswith(code[1]) or initials.startswith(code[1])):
            return True
    return False


def _has_last_name(alias: str, first: str, last: str) -> bool:
    """Whether a written name holds the last name; "li" is not in "lin"."""
    words = alias.split()
    if len(last) < 4:
        return last in words or alias in (first + last, first[0] + last)
    # "ann stonemailto…", "astone"
    return last in alias if len(words) == 1 else any(
        w == last or w.startswith(last + "mailto") for w in words
    )


def only_misspelled(name: str, written: list[str]) -> bool:
    """Whether every other last name written for a person is this one misspelled.

    "Ann Stonne" may be Ann Stone or not, so the caller asks for more proof.
    """
    words = _plain(normalize_name(_shown(name, "Person"), "Person")).split()
    if len(words) < 2:
        return False
    first, last = words[0], words[-1]
    spelled = [_plain(w) for w in written]
    fuller = [w.split() for w in spelled if w.split()[:1] == [first] and len(w.split()) > 1]
    return any(_has_last_name(w, first, last) for w in spelled) and all(
        _alike(rest[-1], last, 0.8) or last.startswith(rest[-1]) or rest[-1].startswith(last)
        for rest in fuller
    )


def _same_conversations(conn: Any, one: str, other: str) -> bool:
    """Whether at least half of the documents naming ``one`` also name ``other``."""
    looked, shared = conn.execute(
        "SELECT count(*), count(*) FILTER (WHERE EXISTS ("
        "  SELECT 1 FROM cmap.chunk c2 JOIN cmap.mention m2 ON m2.chunk_id = c2.id "
        "  WHERE c2.source_id = s.source_id AND m2.entity_id = %s)) "
        "FROM (SELECT DISTINCT c.source_id FROM ("
        "  SELECT chunk_id FROM cmap.mention WHERE entity_id = %s ORDER BY chunk_id LIMIT 200"
        ") m JOIN cmap.chunk c ON c.id = m.chunk_id) s",
        (other, one),
    ).fetchone()
    return shared >= 5 and shared * 2 >= looked


def _person_borne_out(first: str, last: str, spelled: list[str]) -> bool:
    fits = False
    own = other = 0
    for alias in spelled:
        words, compact = alias.split(), alias.replace(" ", "")
        if _has_last_name(alias, first, last):
            own += 1
            # "ann stone", "stone ann", "astone"
            fits = fits or first in compact or compact.startswith(first[0])
        elif len(words) > 1 and words[0] == first and not last.startswith(words[-1]):
            other += 1  # "michael jones" under Michael Smith
        fits = fits or any(
            len(word) >= 3 and (first.startswith(word) or _alike(word, first, 0.8))
            for word in words
        )
    return fits and not (other and other >= own)


def same_name_groups(
    conn: Any,
) -> tuple[list[dict[str, Any]], Counter[str], list[dict[str, Any]]]:
    """Entries of one type that are one thing, largest first in each group.

    Also why groups were left, and the entries whose shown name is not borne out.
    """
    from brain.resolve.resolve import compact_name

    corrections = load_corrections(conn)
    groups: list[dict[str, Any]] = []
    skipped: Counter[str] = Counter()
    doubtful: list[dict[str, Any]] = []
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
            shown = _shown(name, entity_type)
            if entity_type == "Person" and len(normalize_name(shown, "Person").split()) < 2:
                continue
            compact = compact_name(shown)
            if len(compact) >= 3:
                by_name[compact].append((entity_id, name, mentions or 0))
        conn.commit()
        for entries in by_name.values():
            if len(entries) < 2:
                continue
            entries.sort(key=lambda entry: (-entry[2], entry[0]))
            written: dict[str, list[str]] = defaultdict(list)
            for entity_id, alias in conn.execute(
                "SELECT entity_id::text, normalized_name FROM cmap.entity_alias "
                "WHERE entity_id = ANY(%s::uuid[])",
                ([entry[0] for entry in entries],),
            ).fetchall():
                written[entity_id].append(alias)
            fitting = [e for e in entries if borne_out(entity_type, e[1], written[e[0]])]
            sure = {e[0] for e in fitting}
            for entry in entries:
                entity_id, name, mentions = entry
                if entity_id in sure:
                    continue
                if (
                    entity_type == "Person"
                    and sure
                    and only_misspelled(name, written[entity_id])
                    and _same_conversations(conn, entity_id, fitting[0][0])
                ):
                    fitting.append(entry)
                    continue
                doubtful.append(
                    {
                        "type": entity_type,
                        "name": name,
                        "id": entity_id,
                        "mentions": mentions,
                        "written": sorted(written[entity_id])[:5],
                    }
                )
            entries = sorted(fitting, key=lambda entry: (-entry[2], entry[0]))
            if len(entries) < 2:
                skipped["name_not_borne_out"] += 1
                continue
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
    return groups, skipped, doubtful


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
    return "kept_apart_by_an_admin" if _admin_keeps_apart(conn, corrections, ids) else None


def _admin_keeps_apart(conn: Any, corrections: Any, ids: list[str]) -> bool:
    if not corrections.pairs:
        return False
    keys = entity_key_sets(conn, ids)
    names = set().union(*keys.values()) if keys else set()
    return any(
        corr.action in {"reject", "split"} and pair <= names
        for pair, corr in corrections.pairs.items()
    )


def _moves_of(
    conn: Any, name: str, owner: str, spellings: list[str], same: dict[str, str]
) -> tuple[dict[str, list[tuple[str, str]]], int]:
    """One first name: (mention, document) per person they belong to, and the unclear ones."""
    # Only a document with both the bare name and a full one can tell. Asked by spelling:
    # one odd spelling on a busy person's entry would read all of their 245,000 mentions.
    sources = [
        str(row[0])
        for row in conn.execute(
            f"{NAMED_IN} INTERSECT {NAMED_IN}", ([name], spellings)
        ).fetchall()
    ]
    conn.commit()
    to: dict[str, list[tuple[str, str]]] = defaultdict(list)
    several = 0
    for start in range(0, len(sources), SOURCES_PER_READ):
        rows = conn.execute(
            "SELECT c.source_id::text, m.id::text, m.entity_id::text, m.normalized_name, "
            "m.surface_name "
            "FROM cmap.chunk c JOIN cmap.mention m ON m.chunk_id = c.id "
            "WHERE c.source_id = ANY(%s::uuid[]) AND m.entity_type = 'Person' "
            "AND m.entity_id IS NOT NULL "
            "AND (m.normalized_name = %s OR starts_with(m.normalized_name, %s))",
            (sources[start : start + SOURCES_PER_READ], name, name + " "),
        ).fetchall()
        conn.commit()
        named: dict[str, set[str]] = defaultdict(set)
        bare: dict[str, list[str]] = defaultdict(list)
        for source_id, mention_id, entity_id, normalized, surface in rows:
            person = same.get(entity_id, entity_id)
            if normalized != name:
                if not SEVERAL.search(surface):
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
                to[next(iter(people))] += [(mention, source_id) for mention in mentions]
    return to, several


def first_name_moves(
    conn: Any, same: dict[str, str], deadline: float, after: str = "", only: str = ""
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Bare first names held by one person in documents that name another in full.

    ``same`` maps a double entry to the one it belongs to, so two entries of one
    person never count as two people. Only names after ``after`` are looked at, or
    the one name ``only``.
    """
    corrections = load_corrections(conn)
    holder: dict[str, str] = {}
    full: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for name, entity_id in conn.execute(
        "SELECT normalized_name, entity_id::text FROM cmap.entity_alias "
        "WHERE entity_type = 'Person'"
    ).fetchall():
        if _one_word(name):
            holder[name] = entity_id
        elif name.split() and not SEVERAL.search(name):
            full[name.split()[0]].append((name, entity_id))
    conn.commit()
    stats: dict[str, Any] = {
        "names_checked": 0,
        "names_left": 0,
        "names_too_slow": 0,
        "moves": 0,
        "several_named": 0,
        "last_name": after,
    }
    found: list[dict[str, Any]] = []
    for name, held_by in sorted(holder.items()):
        owner = same.get(held_by, held_by)
        others = sorted(n for n, e in full.get(name, ()) if same.get(e, e) != owner)
        if name <= after or not others or (only and name != only):
            continue
        if time.monotonic() > deadline:
            stats["names_left"] += 1
            continue
        try:
            found_to, several = _moves_of(conn, name, owner, others, same)
            # Check after disambiguation so a refused person still counts as named.
            for person in list(found_to):
                ids = [owner, person]
                ids.extend(e for e, target in same.items() if target in (owner, person))
                if _admin_keeps_apart(conn, corrections, ids):
                    del found_to[person]
        except psycopg.errors.QueryCanceled:
            conn.rollback()
            stats["names_too_slow"] += 1
            stats["last_name"] = name
            continue
        stats["last_name"] = name
        stats["names_checked"] += 1
        stats["several_named"] += several
        if found_to:
            to = Counter({person: len(moved) for person, moved in found_to.items()})
            example = {person: moved[0][0] for person, moved in found_to.items()}
            stats["moves"] += to.total()
            found.append(
                {"name": name, "held_by": owner, "to": to, "example": example, "moved": found_to}
            )
    return found, stats


def count_repairs(after: str = "") -> dict[str, Any]:
    """What a repair would join and move, with samples to judge it by."""
    with get_pool().connection() as conn:
        groups, skipped, doubtful = same_name_groups(conn)
        same = {
            entry["id"]: group["entries"][0]["id"]
            for group in groups
            for entry in group["entries"][1:]
        }
        moves, stats = first_name_moves(conn, same, time.monotonic() + MAX_SECONDS, after)
        ids = {m["held_by"] for m in moves} | {person for m in moves for person in m["to"]}
        names: dict[str, str] = dict(
            conn.execute(
                "SELECT id::text, canonical_name FROM cmap.entity WHERE id = ANY(%s::uuid[])",
                (sorted(ids),),
            ).fetchall()
        )
        conn.commit()
    doubtful.sort(key=lambda d: -d["mentions"])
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
            "doubtful": len(doubtful),
            # Both repair steps need every group, including moves via a duplicate.
            "sample": groups,
            "doubtful_sample": doubtful[:SAMPLE],
        },
        "first_name": {
            **stats,
            "names_with_moves": len(moves),
            "sample": [
                {
                    "name": m["name"],
                    "held_by": names.get(m["held_by"]),
                    "held_by_id": m["held_by"],
                    "to": [
                        {
                            "person": names.get(person),
                            "id": person,
                            "mentions": count,
                            "example_mention": m["example"][person],
                        }
                        for person, count in m["to"].most_common()
                    ],
                }
                for m in moves
            ],
        },
    }


def handle_count_repairs(job: dict[str, Any]) -> None:
    """Count, or carry out one ``step`` of the repair; the report stays with the job."""
    payload = job.get("payload") or {}
    if payload.get("step"):
        from brain.resolve.repair_write import handle_step

        handle_step(job)
        return
    report = count_repairs(payload.get("after") or "")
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
