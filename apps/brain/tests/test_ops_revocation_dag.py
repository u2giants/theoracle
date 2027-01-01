"""Last-copy withdrawal updates only its dependency graph."""

from datetime import UTC, datetime

import pytest
from psycopg import Connection
from psycopg.rows import TupleRow
from test_ops_bitemporal_beliefs import day, node, recorded
from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from ops.beliefs import SupportSet, query_beliefs_as_of, record_claim_version
from ops.graph_store import Citation, Derivation, SupportRef, record_edge
from ops.intake_adapter import Message, ingest_message
from ops.revocation import revoke_evidence_item


def evidence(
    conn: Connection[TupleRow], key: str, *, origin: str = "mail", relay: str | None = None,
    copy: str = "one",
) -> tuple[int, SupportRef]:
    item = ingest_message(
        conn, Message(origin, key, "Synthetic source about a late Sample", "fixture", copy,
                      teams_message_key=relay),
    )
    row = conn.execute(
        """SELECT s.id, o.independence_key FROM ops.evidence_span s
           JOIN ops.evidence_occurrence o ON o.evidence_id = s.evidence_id
           WHERE s.evidence_id = %s AND o.provider_copy_id = %s""",
        (item, copy),
    ).fetchone()
    assert row is not None
    return item, SupportRef(str(row[1]), Citation(evidence_span_id=int(row[0])))


def belief(
    conn: Connection[TupleRow], key: str, *sets: tuple[SupportRef, ...],
    derivation: Derivation | None = None,
) -> int:
    return record_claim_version(
        conn, key, claim_kind="practice", statement="Synthetic late Sample",
        valid_from=day(12), known_from=day(20),
        support_sets=[SupportSet(f"support-{idx}", members) for idx, members in enumerate(sets)],
        derivation=derivation,
    )


def test_revocation_is_atomic_and_only_reaches_affected_dependents(
    ops_db: Connection[TupleRow],
) -> None:
    first, source = evidence(ops_db, "original")
    assert evidence(ops_db, "original", copy="two")[0] == first
    second, independent = evidence(ops_db, "independent")
    control = recorded(ops_db)
    root = belief(
        ops_db, "affected", (source,), (independent,),
        derivation=Derivation("root", evidence_item_ids=(first, second)),
    )
    dependent = belief(
        ops_db, "dependent", (control,), derivation=Derivation("child", claim_version_ids=(root,)),
    )
    grandchild = belief(
        ops_db, "grandchild", (control,),
        derivation=Derivation("grandchild", claim_version_ids=(dependent,)),
    )
    unrelated = belief(ops_db, "unrelated", (control,), derivation=Derivation("unrelated"))
    factory, production = node(ops_db, "vendor_factory"), node(ops_db, "production_po")
    lost_edge = record_edge(ops_db, factory, "SUPPLIES", production, supports=[independent])
    safe_edge = record_edge(ops_db, factory, "SUPPLIES", production, supports=[source, control])

    assert not revoke_evidence_item(
        ops_db, first, mailbox_or_channel="fixture", provider_copy_id="one",
    ).item_retracted
    assert ops_db.execute("SELECT status FROM ops.claim_version WHERE id = %s", (root,)).fetchone() == (
        "current",
    )
    result = revoke_evidence_item(ops_db, first, mailbox_or_channel="fixture", provider_copy_id="two")
    assert result.item_retracted and not result.blocked_claim_versions

    # Prove the evidence and all affected outputs change in the same transaction
    # and are restored together by a caller rollback.
    with ops_db.transaction(force_rollback=True):
        result = revoke_evidence_item(ops_db, second)
        assert result.blocked_claim_versions == (root, dependent, grandchild)
        assert result.blocked_edges == (lost_edge,)
        assert ops_db.execute(
            "SELECT retracted_at IS NOT NULL FROM ops.evidence_item WHERE id = %s", (second,),
        ).fetchone() == (True,)
        assert query_beliefs_as_of(
            ops_db, "affected", valid_at=day(15), known_at=datetime.now(UTC),
        ) == []
        assert ops_db.execute(
            """SELECT target_claim_version_id, status FROM ops.derivation_run
               WHERE target_claim_version_id = ANY(%s) ORDER BY target_claim_version_id""",
            ([root, dependent, grandchild, unrelated],),
        ).fetchall() == [
            (root, "blocked"), (dependent, "blocked"), (grandchild, "blocked"), (unrelated, "valid"),
        ]
        assert ops_db.execute(
            "SELECT status FROM ops.edge WHERE id = %s", (safe_edge,),
        ).fetchone() == ("current",)
    assert ops_db.execute(
        "SELECT retracted_at FROM ops.evidence_item WHERE id = %s", (second,),
    ).fetchone() == (None,)
    assert ops_db.execute(
        "SELECT status FROM ops.claim_version WHERE id = %s", (root,),
    ).fetchone() == ("current",)
    revoke_evidence_item(ops_db, second)
    assert not revoke_evidence_item(ops_db, second).item_retracted


def test_cross_channel_copies_are_one_witness_and_lost_conjunction_blocks(
    ops_db: Connection[TupleRow],
) -> None:
    item_a, ref_a = evidence(ops_db, "chat", origin="teams_chat", relay="fixture-thread")
    item_b, ref_b = evidence(ops_db, "forward", relay="fixture-thread")
    item_c, required = evidence(ops_db, "required")
    assert ref_a.independence_key == ref_b.independence_key != required.independence_key
    claim = belief(ops_db, "joint", (ref_a, ref_b, required, ref_b))
    assert ops_db.execute(
        """SELECT count(*), count(DISTINCT m.independence_key)
           FROM ops.support_set_member m JOIN ops.support_set s ON s.id = m.support_set_id
           WHERE s.claim_version_id = %s""",
        (claim,),
    ).fetchone() == (3, 2)
    assert revoke_evidence_item(ops_db, item_a).blocked_claim_versions == ()
    assert revoke_evidence_item(ops_db, item_b).blocked_claim_versions == (claim,)
    assert ops_db.execute(
        "SELECT retracted_at FROM ops.evidence_item WHERE id = %s", (item_c,),
    ).fetchone() == (None,)


def test_revocation_rejects_incomplete_occurrence_key(ops_db: Connection[TupleRow]) -> None:
    item, _ = evidence(ops_db, "incomplete")
    with pytest.raises(ValueError, match="both occurrence"):
        revoke_evidence_item(ops_db, item, mailbox_or_channel="fixture")
