"""Directory assignments and effective-dated expectations from authoritative sources."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from psycopg import Connection
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from ops.spine import MasterRecord, source_rows, sync_nodes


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
