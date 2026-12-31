"""Automatic Person-to-Role lifting (#768 Step 3.1). Zero model calls.

``lift_person_roles`` maps each ``Person`` entity onto one canonical ``Role``
entity and stores it in ``cmap.person_role_map``:

(a) ``directory`` — the person's directory row (exact full name or e-mail
    local part matching a Person alias, unique among active employees) and
    its role (``public.employees.role``, else ``employee_flags.job_title``).
    A bare first name maps only when exactly one active employee carries it
    AND exactly one Person entity answers to it; "John" with two Johns in
    the directory is never auto-assigned.
(b) ``extracted`` — otherwise, the person's ``PERFORMS``/``OWNS`` edges to
    ``Role`` entities, only when they all point at the same role.

``admin`` rows are never overwritten. A re-lift that changes a person's role
keeps the old role in ``previous_role_entity_id`` with ``role_changed_at``.
Afterwards flow steps are re-derived: ``performer_role_entity_id`` and
``observed_person_entity_ids`` follow the performer and the map.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from brain.extract.normalize import normalize_name
from brain.intake.clickup_projection import EMPLOYEE_ALIAS_SOURCE, _employee_alias
from brain.intake.retract import SHARED_SOURCE_SQL

logger = logging.getLogger(__name__)

EXTRACTED_CONFIDENCE = 0.6
ROLE_EDGE_TYPES = ("PERFORMS", "OWNS")
# Written into the query, not passed as a parameter: the planner uses the small
# index of these edges (sql/177) only when it can see no other edge is asked for.
_ROLE_EDGES = (
    f"r.rel_type IN ({', '.join(repr(t) for t in ROLE_EDGE_TYPES)}) "
    "AND r.status = 'current'"
)
# A full lift reads about 1 GB (#1920), so the directory sync runs it only when
# an input changed, and this often anyway for what the stamp below cannot see (an
# entity renamed or retyped in place).
SAFETY_LIFT_SECONDS = 3 * 3600

# The staff rows are few, so their content is compared. The other inputs have too
# many writers to flag one by one, so PostgreSQL's write counters stand for them:
# every insert, update and delete counts, cascades included, and reading them
# reads no table. Entity updates and mention inserts are left out: they happen all
# the time and alone cannot change a role.
_INPUT_STAMP = """
SELECT md5(
  COALESCE((SELECT string_agg(ROW(e.id, e.name, e.email, e.role, e.disabled_at IS NULL,
                                  f.job_title)::text, ',' ORDER BY e.id)
            FROM public.employees e
            LEFT JOIN cmap.employee_flags f ON f.employee_id = e.id), '')
  || (SELECT string_agg(concat_ws(':', t.name,
          CASE WHEN t.ins THEN pg_stat_get_tuples_inserted(t.name::regclass)
                             + pg_stat_get_xact_tuples_inserted(t.name::regclass) END,
          CASE WHEN t.upd THEN pg_stat_get_tuples_updated(t.name::regclass)
                             + pg_stat_get_xact_tuples_updated(t.name::regclass) END,
          pg_stat_get_tuples_deleted(t.name::regclass)
            + pg_stat_get_xact_tuples_deleted(t.name::regclass)), ',' ORDER BY t.name)
      FROM (VALUES ('cmap.relation', true, true), ('cmap.mention', false, true),
                   ('cmap.entity', true, false), ('cmap.entity_alias', true, true),
                   ('cmap.person_role_map', true, true), ('cmap.flow_step', true, true)
           ) AS t(name, ins, upd)))
"""
_lifted: tuple[str, float] | None = None  # (input stamp, when) of the last committed lift


def _role_entity(conn: Any, role_name: str) -> str:
    """Find or create the canonical Role entity for a directory role name."""
    from brain.directory_sync import _upsert_directory_entity

    return _upsert_directory_entity(
        conn, "Role", role_name, "Role in the company directory."
    )[0]


def _person_aliases(conn: Any) -> dict[str, set[str]]:
    """normalized Person name -> Person entity ids answering to it."""
    out: dict[str, set[str]] = {}
    for name, entity_id in conn.execute(
        "SELECT a.normalized_name, a.entity_id::text FROM cmap.entity_alias a "
        "JOIN cmap.entity e ON e.id = a.entity_id "
        "WHERE a.entity_type = 'Person' AND e.entity_type = 'Person'"
    ).fetchall():
        out.setdefault(str(name), set()).add(str(entity_id))
    for name, entity_id in conn.execute(
        "SELECT canonical_name, id::text FROM cmap.entity WHERE entity_type = 'Person'"
    ).fetchall():
        key = normalize_name(str(name or ""), "Person")
        if key:
            out.setdefault(key, set()).add(str(entity_id))
    return out


def _directory_candidates(conn: Any) -> dict[str, str]:
    """Person entity id -> directory role name, unambiguous matches only."""
    rows = conn.execute(
        "SELECT e.id::text, COALESCE(e.name, ''), COALESCE(e.email, ''), "
        "COALESCE(NULLIF(btrim(e.role), ''), NULLIF(btrim(f.job_title), ''), ''), "
        "e.disabled_at IS NULL "
        "FROM public.employees e "
        "LEFT JOIN cmap.employee_flags f ON f.employee_id = e.id ORDER BY e.id"
    ).fetchall()
    employees = [row[:4] for row in rows if row[4]]
    # A Person tied to one staff record by its exact identity alias needs no
    # name match; this also covers former staff (disabled records).
    exact_people: dict[str, set[str]] = {}
    for alias, entity_id in conn.execute(
        "SELECT a.normalized_name, a.entity_id::text FROM cmap.entity_alias a "
        "JOIN cmap.entity e ON e.id = a.entity_id AND e.entity_type = 'Person' "
        "WHERE a.entity_type = 'Person' AND a.source = %s",
        (EMPLOYEE_ALIAS_SOURCE,),
    ).fetchall():
        exact_people.setdefault(str(alias), set()).add(str(entity_id))
    full_counts: dict[str, int] = {}
    first_counts: dict[str, int] = {}
    for _id, name, _email, _role in employees:
        full = normalize_name(str(name), "Person")
        if full:
            full_counts[full] = full_counts.get(full, 0) + 1
            first = full.split()[0]
            first_counts[first] = first_counts.get(first, 0) + 1
    aliases = _person_aliases(conn)
    picked: dict[str, str] = {}
    blocked: set[str] = set()
    exact_ids: set[str] = set()
    for employee_id, _name, _email, role, _active in rows:
        role = str(role).strip()
        holders = exact_people.get(_employee_alias(str(employee_id)), set())
        if not role or len(holders) != 1:
            continue
        person = next(iter(holders))
        if person in picked and picked[person] != role:
            blocked.add(person)
        picked[person] = role
        exact_ids.add(str(employee_id))
    for _id, name, email, role in employees:
        role = str(role).strip()
        if not role or str(_id) in exact_ids:
            continue
        full = normalize_name(str(name), "Person")
        local = normalize_name(
            str(email).split("@", 1)[0].replace(".", " ").replace("_", " "), "Person"
        )
        keys: list[str] = []
        if full and full_counts.get(full) == 1:
            keys.append(full)
        if local and local != full and full_counts.get(local, 0) <= 1:
            keys.append(local)
        first = full.split()[0] if full else ""
        if first and first != full and first_counts.get(first) == 1:
            keys.append(first)
        for key in keys:
            entity_ids = aliases.get(key, set())
            if len(entity_ids) != 1:
                continue  # zero or several Person entities: never guess
            person = next(iter(entity_ids))
            if person in picked and picked[person] != role:
                blocked.add(person)  # two employees claim one entity
            picked[person] = role
    return {k: v for k, v in picked.items() if k not in blocked}


def _extracted_candidates(conn: Any) -> dict[str, str]:
    """Person entity id -> Role entity id from consistent PERFORMS/OWNS edges."""
    rows = conn.execute(
        "SELECT fm.entity_id::text, array_agg(DISTINCT tm.entity_id::text) "
        "FROM cmap.relation r "
        "JOIN cmap.mention fm ON fm.id = r.from_mention_id "
        "JOIN cmap.mention tm ON tm.id = r.to_mention_id "
        "JOIN cmap.entity fe ON fe.id = fm.entity_id AND fe.entity_type = 'Person' "
        "JOIN cmap.entity te ON te.id = tm.entity_id AND te.entity_type = 'Role' "
        "JOIN cmap.chunk c ON c.id = r.chunk_id JOIN cmap.source s ON s.id = c.source_id "
        # Everybody sees this role, also on steps of other documents (#2263).
        f"WHERE {_ROLE_EDGES} AND {SHARED_SOURCE_SQL} "
        "GROUP BY fm.entity_id"
    ).fetchall()
    return {str(p): str(roles[0]) for p, roles in rows if roles and len(roles) == 1}


def _upsert(conn: Any, person: str, role: str, origin: str, confidence: float) -> str:
    """Write one mapping; return 'inserted', 'changed', 'unchanged' or 'admin'."""
    row = conn.execute(
        "SELECT role_entity_id::text, origin FROM cmap.person_role_map "
        "WHERE person_entity_id = %s FOR UPDATE",
        (person,),
    ).fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO cmap.person_role_map "
            "(person_entity_id, role_entity_id, origin, confidence) VALUES (%s, %s, %s, %s)",
            (person, role, origin, confidence),
        )
        return "inserted"
    old_role, old_origin = str(row[0]), str(row[1])
    if old_origin == "admin":
        return "admin"
    if old_role == role:
        if old_origin != origin:
            conn.execute(
                "UPDATE cmap.person_role_map SET origin = %s, confidence = %s, "
                "updated_at = now() WHERE person_entity_id = %s",
                (origin, confidence, person),
            )
        return "unchanged"
    conn.execute(
        "UPDATE cmap.person_role_map SET role_entity_id = %s, origin = %s, "
        "confidence = %s, previous_role_entity_id = %s, role_changed_at = now(), "
        "updated_at = now() WHERE person_entity_id = %s",
        (role, origin, confidence, old_role, person),
    )
    return "changed"


def relift_flow_steps(conn: Any) -> int:
    """Re-derive each step's role and observed people from performer + map."""
    updated = conn.execute(
        """
        UPDATE cmap.flow_step fs SET
          performer_role_entity_id = CASE
            WHEN pe.entity_type = 'Role' THEN fs.performer_entity_id
            WHEN pe.entity_type = 'Person' THEN prm.role_entity_id
            ELSE fs.performer_role_entity_id END,
          observed_person_entity_ids = CASE
            WHEN pe.entity_type = 'Person'
                 AND NOT (fs.performer_entity_id = ANY(fs.observed_person_entity_ids))
            THEN fs.observed_person_entity_ids || fs.performer_entity_id
            ELSE fs.observed_person_entity_ids END
        FROM cmap.entity pe
        LEFT JOIN cmap.person_role_map prm ON prm.person_entity_id = pe.id
        WHERE pe.id = fs.performer_entity_id
          AND (
            fs.performer_role_entity_id IS DISTINCT FROM CASE
              WHEN pe.entity_type = 'Role' THEN fs.performer_entity_id
              WHEN pe.entity_type = 'Person' THEN prm.role_entity_id
              ELSE fs.performer_role_entity_id END
            OR (pe.entity_type = 'Person'
                AND NOT (fs.performer_entity_id = ANY(fs.observed_person_entity_ids)))
          )
        """
    ).rowcount
    # Observed people seen through other sources keep their lifted role too.
    updated += conn.execute(
        """
        UPDATE cmap.flow_step fs SET performer_role_entity_id = prm.role_entity_id
        FROM cmap.person_role_map prm
        WHERE fs.performer_role_entity_id IS NULL
          AND fs.observed_person_entity_ids <> '{}'
          AND prm.person_entity_id = fs.observed_person_entity_ids[1]
        """
    ).rowcount
    return int(updated)


def lift_due(conn: Any) -> str | None:
    """The inputs' stamp when a lift could change something, else None."""
    stamp = str(conn.execute(_INPUT_STAMP).fetchone()[0])
    if _lifted and _lifted[0] == stamp and time.monotonic() - _lifted[1] < SAFETY_LIFT_SECONDS:
        return None
    return stamp


def lift_done(stamp: str) -> None:
    """Remember the stamp of a lift that committed; a restart lifts once again."""
    global _lifted
    _lifted = (stamp, time.monotonic())


def lift_person_roles(conn: Any) -> dict[str, int]:
    """Lift every Person entity onto its Role; does not commit."""
    stats = {
        "directory": 0,
        "extracted": 0,
        "inserted": 0,
        "changed": 0,
        "admin_kept": 0,
        "removed": 0,
        "steps_relifted": 0,
    }
    directory = _directory_candidates(conn)
    role_ids: dict[str, str] = {}
    lifted: set[str] = set()
    for person, role_name in sorted(directory.items()):
        role_id = role_ids.get(role_name) or _role_entity(conn, role_name)
        role_ids[role_name] = role_id
        outcome = _upsert(conn, person, role_id, "directory", 1.0)
        stats["directory"] += 1
        lifted.add(person)
        if outcome == "admin":
            stats["admin_kept"] += 1
        elif outcome in ("inserted", "changed"):
            stats[outcome] += 1
    for person, role_id in sorted(_extracted_candidates(conn).items()):
        if person in lifted:
            continue
        outcome = _upsert(conn, person, role_id, "extracted", EXTRACTED_CONFIDENCE)
        stats["extracted"] += 1
        lifted.add(person)
        if outcome == "admin":
            stats["admin_kept"] += 1
        elif outcome in ("inserted", "changed"):
            stats[outcome] += 1
    # A machine mapping whose evidence disappeared is dropped; admin rows stay.
    stats["removed"] = conn.execute(
        "DELETE FROM cmap.person_role_map WHERE origin <> 'admin' "
        "AND NOT (person_entity_id = ANY(%s::uuid[]))",
        (sorted(lifted),),
    ).rowcount
    stats["steps_relifted"] = relift_flow_steps(conn)
    logger.info("lift_person_roles %s", stats)
    return stats
