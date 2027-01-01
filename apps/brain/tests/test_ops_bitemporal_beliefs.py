"""Separate what happened from when it became known."""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from psycopg import Connection, errors
from psycopg.rows import TupleRow
from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from ops.beliefs import (
    SupportSet,
    correct_claim_version,
    query_beliefs_as_of,
    record_claim_version,
)
from ops.graph_store import Citation, Derivation, SupportRef, record_edge


def day(number: int) -> datetime:
    return datetime(2026, 12, number, tzinfo=UTC)


def insert_id(conn: Connection[TupleRow], sql: str, *params: object) -> int:
    row = conn.execute(sql, params).fetchone()
    assert row is not None
    return int(row[0])


def node(conn: Connection[TupleRow], kind: str, *, active: bool = True) -> int:
    return insert_id(
        conn, "INSERT INTO ops.node (kind, display_name, active) VALUES (%s, %s, %s) RETURNING id",
        kind, f"Synthetic {kind}", active,
    )


def recorded(conn: Connection[TupleRow]) -> SupportRef:
    event = insert_id(
        conn, """INSERT INTO ops.event (activity, basis, record_ref_json)
                 VALUES ('Synthetic stage date', 'recorded', '{"record_id":"TEST"}') RETURNING id""",
    )
    return SupportRef(f"event:{event}", Citation(event_id=event))


def test_four_timestamps_for_late_evidence(ops_db: Connection[TupleRow]) -> None:
    initial = record_claim_version(
        ops_db, "fixture-delay", claim_kind="practice", statement="No delay recorded",
        valid_from=day(12), valid_to=day(21), known_from=day(12), known_to=day(20),
        support_sets=[SupportSet("previous schedule", (recorded(ops_db),))],
    )
    late = record_claim_version(
        ops_db, "fixture-delay", claim_kind="practice", statement="Sample delayed on December 12",
        valid_from=day(12), valid_to=day(21), known_from=day(20),
        support_sets=[SupportSet("late stage record", (recorded(ops_db),))],
    )
    at_the_time, = query_beliefs_as_of(ops_db, "fixture-delay", valid_at=day(15), known_at=day(15))
    looking_back, = query_beliefs_as_of(ops_db, "fixture-delay", valid_at=day(15), known_at=day(25))
    assert at_the_time.id == initial
    assert at_the_time.known_to == looking_back.known_from == day(20)
    assert looking_back.id == late
    assert looking_back.valid_from == day(12)
    assert looking_back.valid_to == day(21)
    assert looking_back.known_to is None
    assert query_beliefs_as_of(ops_db, "fixture-delay", valid_at=day(21), known_at=day(25)) == []
    boundary, = query_beliefs_as_of(ops_db, "fixture-delay", valid_at=day(15), known_at=day(20))
    assert boundary.id == late


def test_correction_replaces_and_reopens_dependents(ops_db: Connection[TupleRow]) -> None:
    supports = [SupportSet("stage record", (recorded(ops_db),))]
    old = record_claim_version(
        ops_db, "fixture-target", claim_kind="practice", statement="Sample delayed six days",
        valid_from=day(12), known_from=day(20), support_sets=supports,
        derivation=Derivation("schedule"),
    )
    downstream = record_claim_version(
        ops_db, "fixture-dependent", claim_kind="practice", statement="Decide due date again",
        valid_from=day(12), known_from=day(20), support_sets=supports,
        derivation=Derivation("downstream", claim_version_ids=(old,)),
    )
    question = insert_id(
        ops_db, """INSERT INTO ops.open_question
                       (question_text, status, resolved_by_claim_version_id)
                   VALUES ('When is the Sample due?', 'resolved', %s) RETURNING id""",
        downstream,
    )
    employee = uuid4()
    with pytest.raises(ValueError, match="reason"):
        correct_claim_version(ops_db, old, new_statement="New", reason=" ", employee_id=employee)
    replacement = correct_claim_version(
        ops_db, old, new_statement="Sample delayed two days", reason="Confirmed stage date",
        employee_id=employee,
    )
    now = datetime.now(UTC)
    prior, = query_beliefs_as_of(ops_db, "fixture-target", valid_at=day(15), known_at=day(25))
    current, = query_beliefs_as_of(ops_db, "fixture-target", valid_at=day(15), known_at=now)
    assert prior.id == old and prior.known_to == current.known_from
    assert current.id == replacement and current.replaces_claim_version_id == old
    assert current.correction_reason == "Confirmed stage date"
    assert current.corrected_by_employee_id == employee
    assert "[DISPUTED]" not in current.statement
    assert query_beliefs_as_of(ops_db, "fixture-dependent", valid_at=day(15), known_at=now) == []
    old_dependent, = query_beliefs_as_of(
        ops_db, "fixture-dependent", valid_at=day(15), known_at=day(25),
    )
    assert old_dependent.id == downstream and old_dependent.known_to == current.known_from
    assert ops_db.execute(
        """SELECT status FROM ops.derivation_run
           WHERE target_claim_version_id = ANY(%s) ORDER BY target_claim_version_id""",
        ([old, downstream],),
    ).fetchall() == [("stale",), ("stale",)]
    assert ops_db.execute(
        "SELECT status, resolved_by_claim_version_id FROM ops.open_question WHERE id = %s",
        (question,),
    ).fetchone() == ("open", None)
    with pytest.raises(ValueError, match="current"):
        correct_claim_version(ops_db, old, new_statement="New", reason="Reason", employee_id=employee)


@pytest.mark.parametrize("relation", ["APPLIES_TO", "MENTIONS", "SUPPLIES"])
def test_invalid_edge_triples_fail_in_python_and_sql(
    ops_db: Connection[TupleRow], relation: str,
) -> None:
    first, second = node(ops_db, "vendor_factory"), node(ops_db, "employee")
    with pytest.raises(ValueError, match="ontology"):
        record_edge(ops_db, first, relation, second, supports=[recorded(ops_db)])
    with pytest.raises(errors.CheckViolation), ops_db.transaction():
        ops_db.execute(
            "INSERT INTO ops.edge (from_node_id, rel_type, to_node_id) VALUES (%s, %s, %s)",
            (first, relation, second),
        )
