"""Stage selection and dependency presentation with isolated graph inputs."""

from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

from ops.answer import retrieve, router
from ops.answer.verify import Recorded, Verified
from ops.graph_store import Citation
from ops.traversal import BlastRadiusHop


@pytest.mark.parametrize(("question", "keys"), [
    ("Show the top 10 overdue obligations", []),
    ("对比15天预算", []),
    ("对比PO-502的15天预算", ["PO-502"]),
    ("Show the top 10 overdue obligations for PO 12345", ["12345"]),
])
def test_question_work_keys(question: str, keys: list[str]) -> None:
    assert retrieve.question_keys(question) == keys


@pytest.mark.parametrize(("question", "expected"), [
    ("Pre-production approval variance", ["pre-production approval"]),
    ("Production approval variance", ["production approval"]),
    ("Pre-production approval and production approval variance", ["pre-production approval", "production approval"]),
    ("Concept approval or Sample variance", ["concept approval", "Sample"]),
    ("Group of Samples variance", ["Group of Samples"]),
])
def test_only_named_stages(question: str, expected: list[str]) -> None:
    with patch.object(retrieve, "stage_findings", return_value=[]) as lookup:
        router._structured(Mock(), uuid4(), router.AnswerRequest(question=question), "stage_variance", ())
    assert [call.kwargs["stage"] for call in lookup.call_args_list] == expected


def dependencies(nodes: list[tuple[str, str]], *, projected: bool = True, descendant: bool = False) -> list[Verified]:
    conn = Mock()
    conn.execute.return_value.fetchone.side_effect = nodes
    hops = []
    receipts = []
    for i in range(1, len(nodes) + 1):
        path = (i - 1, i) if descendant and i == len(nodes) else (i,)
        hops.append(BlastRadiusHop(i, len(path), i, path[-2] if len(path) == 2 else 0, "BLOCKS", {},
                                   Decimal(3) if projected else None, projected, path, (Citation(event_id=i),)))
        receipts.append((Recorded(kind="recorded", ops_evidence_id=str(i), system="ColdLion",
                                  record_key=str(i), occurred_at=datetime(2026, 1, 1, tzinfo=UTC)), i))
    with patch.object(retrieve, "blast_radius_bfs", return_value=hops), \
            patch.object(retrieve, "_graph_receipt", side_effect=receipts):
        return retrieve.dependencies(conn, uuid4(), (0,), Decimal(3), projected_only=projected)


def test_seven_projected_sales_orders_survive_one_step() -> None:
    rows = dependencies([(f"Sales Order {i}", "sales_order") for i in range(7)])
    assert [row.evidence_ids for row in rows] == [(i,) for i in range(1, 8)]


def test_identical_clickup_projections_keep_separate_receipts() -> None:
    first, second = dependencies([("ClickUp task", "clickup_task")] * 2)
    assert first.sentence.finding == second.sentence.finding
    assert first.evidence_ids == (1,) and second.evidence_ids == (2,)


@pytest.mark.parametrize("projected", [True, False])
def test_busy_first_step_preserves_descendant_receipts(projected: bool) -> None:
    nodes = [("ITEM-242", "order_line")] * 61 + [("Sales Order 1", "sales_order")]
    rows = dependencies(nodes, projected=projected, descendant=True)
    assert len(rows) == (60 if projected else 2)
    assert rows[1].evidence_ids == (61, 62)
