"""Master records keep exact, scoped and time-dependent identities."""

from datetime import UTC, datetime
from decimal import Decimal

import psycopg
import pytest
from psycopg.rows import TupleRow
from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from ops.migrate import migrate
from ops.spine import Identifier, MasterRecord, sync_identifiers
from ops.spine.sync_clickup import sync_clickup
from ops.spine.sync_coldlion import sync_coldlion
from ops.spine.sync_designflow import ITEM_SKU, DesignFlowIdentifier, sync_designflow
from ops.spine.sync_directory_and_rules import (
    Expectation,
    RoleAssignment,
    sync_directory,
    sync_expectations,
    sync_rules,
)


def test_exact_master_identities_and_channels(ops_db: psycopg.Connection[TupleRow]) -> None:
    rows = [MasterRecord("item", code, "Fixture Item") for code in ("001234", "1234")]
    design = sync_designflow(
        ops_db, lambda: iter(rows),
        lambda: (DesignFlowIdentifier("item", row.source_id, ITEM_SKU, row.source_id) for row in rows),
    )
    assert sync_designflow(ops_db, rows) == design
    assert design["item", "001234"] != design["item", "1234"]
    sync_identifiers(ops_db, [
        Identifier(ITEM_SKU, row.source_id, design["item", row.source_id]) for row in rows
    ])

    coldlion = sync_coldlion(ops_db, [
        MasterRecord("customer_account", "001", "Fixture Account", {"channel": channel})
        for channel in ("store", "website", "marketplace")
    ] + [MasterRecord("licensor", "VM", "Source label")])
    assert len(set(coldlion.values())) == 4
    assert set(coldlion) == {
        ("customer_account", "store:001"), ("customer_account", "website:001"),
        ("customer_account", "marketplace:001"), ("licensor", "VM"),
    }
    assert ops_db.execute(
        "SELECT display_name FROM ops.node WHERE id = %s", (coldlion["licensor", "VM"],)
    ).fetchone() == ("Paramount",)
    with pytest.raises(ValueError, match="explicit channel"):
        sync_coldlion(ops_db, [MasterRecord("customer_account", "001", "Fixture Account")])

    clickup = sync_clickup(ops_db, [MasterRecord("clickup_task", "task-1", "Private fixture")])
    assert ops_db.execute(
        "SELECT display_name FROM ops.node WHERE id = %s", (clickup["clickup_task", "task-1"],)
    ).fetchone() == ("task-1",)


def test_effective_periods_and_settled_rules(ops_db: psycopg.Connection[TupleRow]) -> None:
    previous, current = sync_designflow(ops_db, [
        MasterRecord("stage_definition", code, code) for code in ("mg-old", "mg-new")
    ]).values()
    transition = datetime(2025, 1, 1, tzinfo=UTC)
    old = Identifier("designflow.mg01", "01-2", previous)
    sync_identifiers(ops_db, [old])
    sync_identifiers(ops_db, [
        Identifier("designflow.mg01", "01-2", current, transition),
        Identifier("designflow.mg01", "01-2", previous, valid_to=transition),
    ])
    sync_identifiers(ops_db, [old])
    for at, expected in ((datetime(2024, 12, 31, tzinfo=UTC), previous), (transition, current)):
        assert ops_db.execute(
            """
            SELECT node_id, normalized_code FROM ops.identifier
            WHERE namespace = 'designflow.mg01' AND raw_code = '01-2'
              AND valid_from <= %s AND coalesce(valid_to, 'infinity') > %s
            """,
            (at, at),
        ).fetchall() == [(expected, "01-2")]
    with pytest.raises(psycopg.errors.ExclusionViolation):
        sync_identifiers(ops_db, [Identifier("designflow.mg01", "01-2", current)])

    stage = Expectation("plm.stage_duration", "sample", "fixture/plm", "Sample", Decimal(15))
    sync_expectations(ops_db, [stage])
    sync_expectations(ops_db, [stage])
    with pytest.raises(psycopg.errors.ExclusionViolation):
        sync_expectations(ops_db, [
            Expectation("plm.stage_duration", "sample", "fixture/plm", "Sample", Decimal(20), transition),
        ])

    nodes = sync_rules(ops_db, [
        Expectation("business_rule", "confirmed", "fixture/rules", payload={"status": "settled"}),
        Expectation("business_rule", "proposed", "fixture/rules", payload={"status": "proposed"}),
        Expectation("standard_term", "Sample", "fixture/terms"),
    ])
    assert set(nodes) == {("business_rule", "confirmed"), ("standard_term", "Sample")}
    assert ops_db.execute(
        "SELECT count(*) FROM ops.expectation_version WHERE scope_key = 'proposed'"
    ).fetchone() == (0,)


def test_directory_roles_use_ids(ops_db: psycopg.Connection[TupleRow]) -> None:
    rows = [
        MasterRecord("employee", "employee-a", "Fixture"),
        MasterRecord("employee", "employee-b", "Fixture"),
        MasterRecord("role", "sourcing", "Sourcing personnel"),
    ]
    assignments = [RoleAssignment("employee-b", "sourcing", "DesignFlow directory")]
    nodes = sync_directory(ops_db, rows, assignments)
    sync_directory(ops_db, rows, assignments)
    assert ops_db.execute("SELECT person_node_id FROM ops.role_assignment").fetchall() == [
        (nodes["employee", "employee-b"],)
    ]
    assert ops_db.execute(
        "SELECT count(*) FROM ops.identifier WHERE lower(raw_code) = 'fixture'"
    ).fetchone() == (0,)


def test_stage_four_migrations_replay(ops_dsn: str, ops_db: psycopg.Connection[TupleRow]) -> None:
    from ops.migrate import SQL_DIR

    migrate(ops_dsn, replay_all=True)
    expected = len(list(SQL_DIR.glob("*.sql")))
    assert expected >= 5
    assert ops_db.execute("SELECT count(*) FROM ops.schema_file").fetchone() == (expected,)
