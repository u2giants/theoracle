"""Master records keep exact, scoped and time-dependent identities."""

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import psycopg
import pytest
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb
from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from ops import spine
from ops.migrate import migrate
from ops.spine import Identifier, MasterRecord, sync_identifiers, sync_nodes
from ops.spine.runner import read_clickup
from ops.spine.sync_clickup import sync_clickup, sync_task_history
from ops.spine.sync_coldlion import sync_coldlion
from ops.spine.sync_designflow import ITEM_SKU, DesignFlowIdentifier, sync_designflow
from ops.spine.sync_directory_and_rules import (
    Expectation,
    RoleAssignment,
    sync_directory,
    sync_expectations,
    sync_rules,
)


@pytest.mark.parametrize(("before", "after", "expected"), [
    ("Open", "DONE", ("open", "done")),
    ({"type": "CUSTOM"}, {"type": "closed"}, ("custom", "closed")),
    ("custom label", True, (None, None)),
])
def test_read_clickup_status_history(
    ops_db: psycopg.Connection[TupleRow],
    before: object,
    after: object,
    expected: tuple[str | None, str | None],
) -> None:
    ops_db.execute(
        """
        INSERT INTO cmap.clickup_task_event (event_key, task_id, kind, field, "before", "after", at)
        VALUES ('fixture-transition', 'fixture-task', 'history', 'status', %s, %s, now())
        """,
        (Jsonb(before), Jsonb(after)),
    )

    change, = read_clickup(ops_db)
    assert change.event_id == "fixture-transition"
    assert change.change == "status"
    assert (change.before_status, change.after_status) == expected


@pytest.mark.parametrize("legacy", [(None, None), ("open", None), (None, "done")])
def test_clickup_status_replay_fills_only_unknowns(
    ops_db: psycopg.Connection[TupleRow], legacy: tuple[str | None, str | None],
) -> None:
    ops_db.execute("""
        INSERT INTO cmap.clickup_task_event (event_key, task_id, kind, field, "before", "after", at)
        VALUES ('transition', 'task', 'history', 'status', %s, %s, now())
        """, (Jsonb({"type": "open"} if legacy[0] else "Open"),
              Jsonb({"type": "done"} if legacy[1] else {"type": "DONE"})))
    change, = read_clickup(ops_db)
    previous = replace(change, before_status=legacy[0], after_status=legacy[1])
    assert sync_task_history(ops_db, [previous]) == 1
    [(event_id,)] = ops_db.execute("SELECT id FROM ops.event").fetchall()
    with pytest.raises(ValueError, match="source event ID was reused"):
        sync_task_history(ops_db, [replace(change, origin="webhook")])
    assert sync_task_history(ops_db, [change]) == 1
    assert sync_task_history(ops_db, [change]) == 1
    assert ops_db.execute("""
        SELECT id, record_ref_json #>> '{provenance,before_status}', record_ref_json #>> '{provenance,after_status}'
        FROM ops.event
        """).fetchall() == [(event_id, "open", "done")]
    with pytest.raises(ValueError, match="source event ID was reused"):
        sync_task_history(ops_db, [replace(change, after_status="closed")])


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


def test_node_batches_preserve_exact_identities(
    ops_db: psycopg.Connection[TupleRow], monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(spine, "_NODE_BATCH_SIZE", 2)
    rows = [
        MasterRecord("item", "001-A", "First item"),
        MasterRecord("item", "1-A", "Second item"),
        MasterRecord("item", "1-a", "Third item"),
        MasterRecord("role", "1-A", "Role"),
        MasterRecord("role", "2-B", "Second role"),
    ]
    nodes = sync_nodes(ops_db, "batch_fixture", [*rows, rows[0]])
    assert nodes.keys() == {(row.kind, row.source_id) for row in rows}
    assert len(set(nodes.values())) == len(rows)
    assert sync_nodes(ops_db, "batch_fixture", reversed(rows)) == nodes
    updated = MasterRecord("role", "2-B", "Updated role", active=False)
    assert sync_nodes(ops_db, "batch_fixture", [*rows[:-1], updated]) == nodes
    assert ops_db.execute(
        "SELECT display_name, active FROM ops.node WHERE id = %s", (nodes["role", "2-B"],)
    ).fetchone() == ("Updated role", False)
    identifiers = ops_db.execute("""
        SELECT namespace, raw_code, normalized_code, node_id
        FROM ops.identifier WHERE namespace IN ('batch_fixture.item', 'batch_fixture.role')
        """).fetchall()
    assert sorted(identifiers) == sorted(
        (f"batch_fixture.{kind}", code, code.lower(), node_id)
        for (kind, code), node_id in nodes.items()
    )
    assert ops_db.execute("SELECT count(*) FROM ops.node").fetchone() == (len(rows),)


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
