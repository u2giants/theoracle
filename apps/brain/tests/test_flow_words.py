"""#2263: a process keeps no words of a document that not everyone may read."""

from __future__ import annotations

from typing import Any

import pytest
from flow_seed import make_flow, mention, source

from brain.flow_words import (
    follow_rebuilt_conversations,
    forget_flow_words,
    still_shared,
)
from brain.intake.retract import retract_or_delete_source_data
from brain.visibility import _set_visibility


@pytest.fixture(autouse=True)
def _no_messages(db: Any) -> None:
    db.execute("TRUNCATE cmap.intake_item, cmap.intake_thread CASCADE")
    db.commit()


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
    assert still_shared(db, flow["source"])
    _set_visibility(db, flow["source"], "restricted", [], "synthetic", False)
    assert not still_shared(db, flow["source"])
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


QUOTE = "The synthetic team files the approved sheet."


def _conversation(db: Any, key: str = "thread-a") -> dict[str, Any]:
    """A process from one stored conversation of two messages."""
    src = source(db, "Synthetic conversation", kind="transcript")
    db.execute(
        "UPDATE cmap.source SET origin = 'email', external_ref = %s WHERE id = %s", (key, src)
    )
    flow = make_flow(
        db,
        "Synthetic filing",
        [{"name": QUOTE[:-1], "input": "private words"}],
        trigger="private words",
        source_id=src,
    )
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, title, verdict, source_id) "
        "VALUES ('email', %s, 'Synthetic', 'kept', %s)",
        (key, src),
    )
    _message(db, key, "m1", QUOTE)
    _message(db, key, "m2", "Another synthetic message.")
    db.commit()
    return flow


def _message(db: Any, key: str, external_id: str, body: str) -> None:
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, body_text, content_hash) "
        "VALUES ('email', %s, %s, %s, %s)",
        (external_id, key, body, external_id),
    )


def _withdraw(db: Any, external_id: str, reason: str = "last_copy") -> None:
    from brain.intake.retract import retract_intake_item

    db.execute(
        "UPDATE cmap.intake_item SET withdrawal_reason = %s WHERE external_id = %s",
        (reason, external_id),
    )
    assert retract_intake_item(db, "email", external_id)
    db.commit()


def test_a_step_stays_while_a_live_message_says_it(db: Any) -> None:
    flow = _conversation(db)
    _withdraw(db, "m2")
    assert _steps(db, flow["id"])[1][0] == "private words"
    assert follow_rebuilt_conversations() == 0  # not rebuilt yet
    # The rebuilt conversation, read again.
    new = source(db, "Synthetic conversation", kind="transcript")
    db.execute(
        "UPDATE cmap.source SET origin = 'email', external_ref = 'thread-a' WHERE id = %s", (new,)
    )
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}'::jsonb, %s, 5)",
        (new, QUOTE),
    )
    db.execute("UPDATE cmap.intake_thread SET source_id = %s", (new,))
    db.commit()
    assert follow_rebuilt_conversations() == 1
    assert follow_rebuilt_conversations() == 0
    assert db.execute(
        "SELECT c.source_id::text, s.input FROM cmap.flow_step s "
        "JOIN cmap.mention m ON m.id = s.evidence_relation_ids[1] "
        "JOIN cmap.chunk c ON c.id = m.chunk_id WHERE s.flow_id = %s",
        (flow["id"],),
    ).fetchall() == [(new, "private words")]
    # Its own message goes now, so the words go with it.
    _withdraw(db, "m1")
    assert _steps(db, flow["id"]) == {}


def test_a_step_goes_with_the_message_that_said_it(db: Any) -> None:
    flow = _conversation(db)
    _withdraw(db, "m1")
    assert _steps(db, flow["id"]) == {}


def test_an_erasure_takes_the_whole_conversations_words(db: Any) -> None:
    flow = _conversation(db)
    _withdraw(db, "m2", "mandatory_erasure")
    assert _steps(db, flow["id"]) == {}


def test_a_replaced_document_keeps_its_words_until_the_copy_goes(db: Any) -> None:
    flow, other = _seed(db)
    new = source(db, "Synthetic newer copy")
    retract_or_delete_source_data(db, [flow["source"]], replaced_by={flow["source"]: new})
    assert _steps(db, flow["id"])[1][0] == "private words"
    row = db.execute(
        "SELECT trigger, sources::text[] FROM cmap.process_flow WHERE id = %s", (flow["id"],)
    ).fetchone()
    assert row == ("private words", [new, other])
    retract_or_delete_source_data(db, [new])
    assert set(_steps(db, flow["id"])) == {2, 3}
    assert db.execute(
        "SELECT trigger FROM cmap.process_flow WHERE id = %s", (flow["id"],)
    ).fetchone() == (None,)
