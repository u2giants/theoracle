"""#2263: a process keeps no words of a document that not everyone may read."""

from __future__ import annotations

from typing import Any

from flow_seed import make_flow, mention, source

from brain.process_pass import _still_shared, forget_flow_words
from brain.visibility import _set_visibility


def _steps(db: Any, flow_id: str) -> dict[int, tuple[Any, ...]]:
    return {
        r[0]: r[1:]
        for r in db.execute(
            "SELECT ordinal, input, performer_entity_id, branch_of, "
            "cardinality(evidence_relation_ids) FROM cmap.flow_step WHERE flow_id = %s",
            (flow_id,),
        ).fetchall()
    }


def _seed(db: Any) -> tuple[dict[str, Any], str]:
    """Steps 1 and 2 are the first document's, step 3 the second's; both back 2."""
    other = source(db, "Synthetic open guide")
    flow = make_flow(
        db,
        "Synthetic approval",
        [
            {"name": "Synthetic send", "input": "private words"},
            {"name": "Synthetic check", "input": "private words", "performer": "Synthetic role"},
            {"name": "Synthetic file", "input": "open words", "source_id": other, "branch_of": 1},
        ],
        trigger="private words",
        outcome="private words",
    )
    step_id = db.execute(
        "SELECT step_entity_id::text FROM cmap.flow_step WHERE flow_id = %s AND ordinal = 2",
        (flow["id"],),
    ).fetchone()[0]
    also = mention(db, other, step_id, "Synthetic check", "Step", "Synthetic check, too.")
    db.execute(
        "UPDATE cmap.flow_step SET evidence_relation_ids = evidence_relation_ids || %s::uuid "
        "WHERE flow_id = %s AND ordinal = 2",
        (also, flow["id"]),
    )
    db.execute(
        "UPDATE cmap.process_flow SET sources = sources || %s::uuid WHERE id = %s",
        (other, flow["id"]),
    )
    db.execute("UPDATE cmap.source SET read_notes = '{\"process_pass\": \"x\"}'")
    db.commit()
    return flow, other


def test_a_restricted_document_leaves_no_words_in_a_process(db: Any) -> None:
    flow, other = _seed(db)
    assert _still_shared(db, flow["source"])
    _set_visibility(db, flow["source"], "restricted", [], "synthetic", False)
    assert not _still_shared(db, flow["source"])
    steps = _steps(db, flow["id"])
    # Step 1 had no other document; step 2 waits for the other one's words.
    assert steps == {2: (None, None, None, 1), 3: ("open words", None, None, 1)}
    row = db.execute(
        "SELECT title, trigger, outcome, main_steps, understood_version, sources::text[] "
        "FROM cmap.process_flow WHERE id = %s",
        (flow["id"],),
    ).fetchone()
    assert row == ("Synthetic approval", None, None, None, None, [other])
    unread = db.execute(
        "SELECT count(*) FROM cmap.source WHERE NOT read_notes ? 'process_pass'"
    ).fetchone()[0]
    assert unread == 2


def test_closing_another_document_changes_only_its_own_step(db: Any) -> None:
    flow, other = _seed(db)
    assert forget_flow_words(db, [other]) == 1
    steps = _steps(db, flow["id"])
    assert set(steps) == {1, 2}
    assert steps[2][0] == "private words" and steps[2][3] == 1
    assert db.execute(
        "SELECT trigger, main_steps FROM cmap.process_flow WHERE id = %s", (flow["id"],)
    ).fetchone() == ("private words", None)


def test_a_process_of_closed_documents_only_goes(db: Any) -> None:
    flow, other = _seed(db)
    forget_flow_words(db, [flow["source"], other])
    assert db.execute("SELECT count(*) FROM cmap.process_flow").fetchone()[0] == 0
