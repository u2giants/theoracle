"""Directory assignments and effective-dated expectations from authoritative sources."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from psycopg import Connection
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from ops.spine import MasterRecord, source_rows, sync_nodes
from ops.spine.sync_designflow import stage_scope


@dataclass(frozen=True)
class RoleAssignment:
    employee_id: str
    role_id: str
    source_authority: str
    department_id: str | None = None
    valid_from: datetime | None = None
    valid_to: datetime | None = None


@dataclass(frozen=True)
class Expectation:
    expectation_kind: str
    scope_key: str
    source_ref: str
    stage_name: str | None = None
    budget_days: Decimal | None = None
    valid_from: datetime | None = None
    valid_to: datetime | None = None
    payload: Mapping[str, object] = field(default_factory=dict)


def sync_directory(
    conn: Connection[TupleRow],
    rows: Iterable[MasterRecord] | Callable[[], Iterable[MasterRecord]],
    assignments: Iterable[RoleAssignment] | Callable[[], Iterable[RoleAssignment]] = (),
) -> dict[tuple[str, str], int]:
    """Resolve roles by scoped directory IDs, never by first names."""
    with conn.transaction(), conn.cursor() as cursor:
        nodes = sync_nodes(conn, "directory", source_rows(rows))
        cursor.executemany(
            """
            INSERT INTO ops.role_assignment
                (person_node_id, role_node_id, department_node_id, source_authority, valid_from, valid_to)
            VALUES (%s, %s, %s, %s, coalesce(%s::timestamptz, '-infinity'), %s)
            ON CONFLICT (person_node_id, role_node_id, department_node_id, valid_from, source_authority)
            DO UPDATE SET valid_to = EXCLUDED.valid_to
            WHERE ops.role_assignment.valid_to IS NULL AND EXCLUDED.valid_to IS NOT NULL
            """,
            [
                (nodes["employee", row.employee_id], nodes["role", row.role_id],
                 nodes["department", row.department_id] if row.department_id is not None else None,
                 row.source_authority, row.valid_from, row.valid_to)
                for row in source_rows(assignments)
            ],
        )
    return nodes


def sync_expectations(
    conn: Connection[TupleRow],
    rows: Iterable[Expectation] | Callable[[], Iterable[Expectation]],
) -> None:
    """Load structured budgets, SLAs, settled business rules and canonical standard terms.

    Rule projections must explicitly be settled. The caller supplies the canonical source
    reference and effective dates. The database rejects overlapping meanings.
    """
    versions = sorted(
        (r for r in source_rows(rows)
         if r.expectation_kind != "business_rule" or r.payload.get("status") == "settled"),
        key=lambda r: r.valid_to is None,
    )
    with conn.transaction(), conn.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ops.expectations'))")
        cursor.executemany(
            """
            WITH prior AS (
                UPDATE ops.expectation_version SET valid_to = coalesce(valid_to, %(end)s)
                WHERE expectation_kind = %(kind)s AND scope_key = %(scope)s
                  AND valid_from = coalesce(%(start)s::timestamptz, '-infinity')
                  AND (valid_to IS NULL OR %(end)s::timestamptz IS NULL OR valid_to = %(end)s)
                  AND (stage_name, budget_days, rule_payload_json, source_ref)
                      IS NOT DISTINCT FROM (%(stage)s, %(budget)s, %(payload)s, %(ref)s)
                RETURNING id
            )
            INSERT INTO ops.expectation_version (
                expectation_kind, scope_key, stage_name, budget_days, rule_payload_json,
                source_ref, valid_from, valid_to
            )
            SELECT %(kind)s, %(scope)s, %(stage)s, %(budget)s, %(payload)s, %(ref)s,
                   coalesce(%(start)s::timestamptz, '-infinity'), %(end)s
            WHERE NOT EXISTS (SELECT 1 FROM prior)
            """,
            [
                {"kind": r.expectation_kind, "scope": r.scope_key, "stage": r.stage_name,
                 "budget": r.budget_days, "payload": Jsonb(dict(r.payload)), "ref": r.source_ref,
                 "start": r.valid_from, "end": r.valid_to}
                for r in versions
            ],
        )


def sync_rules(
    conn: Connection[TupleRow],
    rows: Iterable[Expectation] | Callable[[], Iterable[Expectation]],
) -> dict[tuple[str, str], int]:
    """Load rule and term identities alongside their authoritative versions."""
    projections = tuple(
        row for row in source_rows(rows)
        if row.expectation_kind == "standard_term"
        or (row.expectation_kind == "business_rule" and row.payload.get("status") == "settled")
    )
    with conn.transaction():
        nodes = sync_nodes(conn, "shared-db", (
            MasterRecord(row.expectation_kind, row.scope_key, row.stage_name or row.scope_key)
            for row in projections
        ))
        sync_expectations(conn, projections)
    return nodes


def sync_live_directory(
    conn: Connection[TupleRow], source: Connection[TupleRow], observed_at: datetime,
) -> int:
    employees = source.execute("""
        SELECT id::text, coalesce(nullif(btrim(name), ''), id::text),
               nullif(btrim(department), ''), disabled_at IS NULL
        FROM public.employees
        """).fetchall()
    roles = source.execute("""
        SELECT employee_id::text, btrim(role_name) FROM public.employee_directory_roles
        WHERE nullif(btrim(role_name), '') IS NOT NULL
        """).fetchall()
    records = [MasterRecord("employee", key, name, active=active) for key, name, _, active in employees]
    records.extend(MasterRecord("department", name, name) for _, _, name, _ in employees if name)
    records.extend(MasterRecord("role", role, role) for _, role in roles)
    departments = {key: dept for key, _, dept, active in employees if active}
    authority = "public.employee_directory_roles"
    with conn.transaction():
        nodes = sync_directory(conn, records)
        desired = {
            (nodes["employee", key], nodes["role", role],
             nodes["department", dept] if (dept := departments[key]) else None): (key, role, dept)
            for key, role in roles if key in departments
        }
        current = {
            (person, role, dept): key
            for key, person, role, dept in conn.execute("""
                SELECT id, person_node_id, role_node_id, department_node_id
                FROM ops.role_assignment WHERE valid_to IS NULL AND source_authority = %s
                """, (authority,))
        }
        with conn.cursor() as cursor:
            cursor.executemany("UPDATE ops.role_assignment SET valid_to = %s WHERE id = %s",
                               [(observed_at, key) for pair, key in current.items() if pair not in desired])
        sync_directory(conn, records, [
            RoleAssignment(person, role, authority, dept, observed_at)
            for pair, (person, role, dept) in desired.items() if pair not in current
        ])
    return len(desired)


def live_stage_expectations(source: Connection[TupleRow]) -> list[Expectation]:
    return [
        Expectation(
            "plm.stage_duration", stage_scope(stage_id, kind, value), f"plm.stage_duration/{key}",
            "concept approval" if catalog == "licensing" and stage in {"Submission", "Re-Submission (1 Time)"}
            else stage, duration / Decimal(1440) if unit == "minutes" else duration,
            payload={"catalog": catalog, "scope_kind": kind, "scope_value": value},
        )
        for key, stage_id, stage, kind, value, duration, catalog, unit in source.execute("""
            SELECT d.id, s.id, s.name, d.scope_kind, d.scope_value, d.duration, l.key, l.duration_unit
            FROM plm.stage_duration d JOIN plm.stage s ON s.id = d.stage_id
            JOIN plm.stage_list l ON l.id = s.list_id
            WHERE s.active AND d.duration IS NOT NULL
            """)
    ]


def reconcile_expectations(
    conn: Connection[TupleRow], rows: Iterable[Expectation], observed_at: datetime,
) -> int:
    """Version complete production snapshots at their observation time."""
    desired = {(row.expectation_kind, row.scope_key): row for row in rows}
    with conn.transaction(), conn.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ops.expectations'))")
        current = {
            (kind, scope): (key, name, budget, payload, ref)
            for key, kind, scope, name, budget, payload, ref in conn.execute("""
                SELECT id, expectation_kind, scope_key, stage_name, budget_days, rule_payload_json, source_ref
                FROM ops.expectation_version
                WHERE valid_to IS NULL AND (
                    source_ref LIKE 'plm.stage_duration/%' OR source_ref LIKE 'https://github.com/popcre/shared-db/blob/%'
                )
                """)
        }
        changed = {
            pair: row for pair, row in desired.items() if pair not in current
            or current[pair][1:4] != (row.stage_name, row.budget_days, dict(row.payload))
        }
        cursor.executemany("UPDATE ops.expectation_version SET valid_to = %s WHERE id = %s", [
            (observed_at, value[0]) for pair, value in current.items() if pair in changed or pair not in desired
        ])
        cursor.executemany("""
            INSERT INTO ops.expectation_version
                (expectation_kind, scope_key, stage_name, budget_days, rule_payload_json, source_ref, valid_from)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, [(r.expectation_kind, r.scope_key, r.stage_name, r.budget_days, Jsonb(dict(r.payload)),
                   r.source_ref, observed_at) for r in changed.values()])
        nodes = sync_nodes(conn, "shared-db", (
            MasterRecord(row.expectation_kind, row.scope_key, row.stage_name or row.scope_key)
            for row in desired.values() if row.expectation_kind in {"business_rule", "standard_term"}
        ))
        # Many scoped budgets can describe the same canonical transition.
        stages = {
            name.casefold(): name for row in desired.values()
            if row.expectation_kind == "plm.stage_duration" and (name := (row.stage_name or "").strip())
        }
        nodes.update(sync_nodes(conn, "designflow", (
            MasterRecord("stage_definition", key, name)
            for key, name in stages.items()
        )))
        conn.execute("""
            UPDATE ops.node n SET active = false, updated_at = clock_timestamp()
            FROM ops.identifier i WHERE n.id = i.node_id
              AND i.namespace IN ('shared-db.business_rule', 'shared-db.standard_term', 'designflow.stage_definition')
              AND n.active AND NOT (n.id = ANY(%s::bigint[]))
            """, (list(nodes.values()),))
    return len(desired)
