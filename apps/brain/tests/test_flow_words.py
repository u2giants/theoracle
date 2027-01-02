"""#2263: a process keeps no words of a document that not everyone may read."""

from __future__ import annotations

import base64
import uuid
from typing import Any

import pytest
from flow_seed import make_flow, mention, source

from brain.flow_words import (
    _COPY_MENTION,
    follow_rebuilt_conversations,
    forget_flow_words,
    still_shared,
)
from brain.intake.finish_closing import handle_finish_closing
from brain.intake.graph_mail import exchange_conversation_key
from brain.intake.retract import retract_or_delete_source_data
from brain.visibility import _set_visibility


@pytest.fixture(autouse=True)
def _no_messages(db: Any) -> None:
    db.execute(
        "TRUNCATE cmap.intake_item, cmap.intake_thread, cmap.email_conversation_alias CASCADE"
    )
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


def _rebuild(
    db: Any, key: str, *texts: str, into: str | None = None, scope: str = "workspace"
) -> str:
    """Withdraw a conversation's source; its thread, or ``into``, gets a new one."""
    db.execute(
        "UPDATE cmap.source SET retracted_at = now() WHERE external_ref = %s AND origin = 'email'",
        (key,),
    )
    new = source(db, "Synthetic conversation", kind="transcript")
    db.execute(
        "UPDATE cmap.source SET origin = 'email', external_ref = %s, visibility_scope = %s "
        "WHERE id = %s",
        (into or key, scope, new),
    )
    for n, text in enumerate(texts):
        db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, %s, '{}'::jsonb, %s, 5)",
            (new, n, text),
        )
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, title, verdict, source_id) "
        "VALUES ('email', %s, 'Synthetic', 'kept', %s) "
        "ON CONFLICT (origin, thread_key) DO UPDATE SET source_id = EXCLUDED.source_id",
        (into or key, new),
    )
    db.commit()
    return new


def _stored(db: Any) -> tuple[list[Any], list[Any]]:
    """Every word of the flows, and the source each step's evidence is in."""
    words = db.execute(
        "SELECT f.id::text, f.title, f.trigger, f.outcome, f.version, f.main_trigger, "
        "f.main_steps #- '{0,evidence_ids}', s.ordinal, s.step_entity_id::text, s.input, "
        "s.output, s.decision FROM cmap.process_flow f "
        "JOIN cmap.flow_step s ON s.flow_id = f.id ORDER BY 1, 8"
    ).fetchall()
    held_by = db.execute(
        "SELECT s.flow_id::text, s.evidence_relation_ids::text[], c.source_id::text, m.quote, "
        "f.main_steps #>> '{0,evidence_ids,0}' FROM cmap.flow_step s "
        "JOIN cmap.process_flow f ON f.id = s.flow_id "
        "LEFT JOIN cmap.mention m ON m.id = s.evidence_relation_ids[1] "
        "LEFT JOIN cmap.chunk c ON c.id = m.chunk_id ORDER BY 1"
    ).fetchall()
    return words, held_by


@pytest.mark.parametrize("by_id", [False, True])
def test_finish_closing_uses_only_the_cleaned_conversation(db: Any, by_id: bool) -> None:
    flow = _conversation(db)
    # Q126: m1 still holds QUOTE, but the published conversation lost that line.
    _rebuild(db, "thread-a", "Another synthetic message.")
    group = {"source_ids": [flow["source"]]} if by_id else {"withdrawn_since": "2000-01-01"}
    handle_finish_closing({"id": None, "payload": {**group, "act": True}})
    assert _steps(db, flow["id"]) == {}


def test_finish_closing_moves_only_selected_evidence(db: Any) -> None:
    _conversation(db)
    new = _rebuild(db, "thread-a", QUOTE)
    before = _stored(db)
    with pytest.raises(ValueError):
        handle_finish_closing({"id": None, "payload": {"withdrawn_since": "bad", "act": True}})
    assert _stored(db) == before
    handle_finish_closing({"id": None, "payload": {"withdrawn_since": "9999-01-01", "act": True}})
    assert _stored(db) == before
    handle_finish_closing({"id": None, "payload": {"withdrawn_since": "2000-01-01", "act": True}})
    assert _stored(db)[1][0][2] == new


def _mailbox_key(conversation: bytes) -> str:
    """The same conversation, as one more mailbox names it."""
    raw = bytes.fromhex("00042400") + str(uuid.uuid4()).encode() + bytes.fromhex("001000")
    return base64.urlsafe_b64encode(raw + conversation).decode()


@pytest.mark.parametrize("merged", [False, True])
def test_a_rebuilt_conversation_takes_the_evidence_and_keeps_the_words(
    db: Any, merged: bool
) -> None:
    conversation = uuid.uuid4().bytes
    old_key, winner = _mailbox_key(conversation), _mailbox_key(conversation)
    flow = _conversation(db, old_key)
    words, held_by = _stored(db)
    if merged:
        shared = exchange_conversation_key(old_key)
        assert shared and shared == exchange_conversation_key(winner)
        db.execute("DELETE FROM cmap.intake_thread")
        db.execute(
            "INSERT INTO cmap.email_conversation_alias (conversation_key, thread_key) "
            "VALUES (%s, %s)",
            (shared, winner),
        )
    new = _rebuild(
        db,
        old_key,
        "Another synthetic message.",
        f"Hello. {QUOTE} Bye.",
        into=winner if merged else None,
    )
    assert follow_rebuilt_conversations() == 1
    now_words, now_held_by = _stored(db)
    assert now_words == words
    ((_, evidence, held, quote, summary),) = now_held_by
    assert (held, quote) == (new, QUOTE)
    assert len(evidence) == 1 and evidence != held_by[0][1]
    assert summary == evidence[0]  # the summary points at the same evidence
    assert new in db.execute(
        "SELECT sources::text[] FROM cmap.process_flow WHERE id = %s", (flow["id"],)
    ).fetchone()[0]
    # A second run finds nothing left to move.
    assert follow_rebuilt_conversations() == 0
    assert _stored(db) == (now_words, now_held_by)


@pytest.mark.parametrize(
    ("text", "scope"),
    [("The synthetic team files another sheet.", "workspace"), (QUOTE, "restricted")],
)
def test_nothing_moves_without_the_quote_in_an_open_document(
    db: Any, text: str, scope: str
) -> None:
    _conversation(db)
    before = _stored(db)
    mentions = db.execute("SELECT count(*) FROM cmap.mention").fetchone()
    _rebuild(db, "thread-a", text, scope=scope)
    assert follow_rebuilt_conversations() == 0
    assert _stored(db) == before
    assert db.execute("SELECT count(*) FROM cmap.mention").fetchone() == mentions


def test_one_run_moves_no_more_than_its_limit(db: Any) -> None:
    for n in range(3):
        src = source(db, "Synthetic conversation", kind="transcript")
        db.execute(
            "UPDATE cmap.source SET origin = 'email', external_ref = %s WHERE id = %s",
            (f"thread-{n}", src),
        )
        # Each flow alone has more quotes than one run may move.
        names = [f"The synthetic team files sheet {n}{i}" for i in range(3)]
        make_flow(db, f"Synthetic filing {n}", [{"name": x} for x in names], source_id=src)
        _rebuild(db, f"thread-{n}", *(f"{x}." for x in names))
    assert [follow_rebuilt_conversations(limit=2) for _ in range(6)] == [2, 2, 2, 2, 1, 0]
    assert db.execute(
        "SELECT count(*) FROM cmap.flow_step s JOIN cmap.mention m "
        "ON m.id = s.evidence_relation_ids[1] JOIN cmap.chunk c ON c.id = m.chunk_id "
        "JOIN cmap.source o ON o.id = c.source_id WHERE o.retracted_at IS NULL"
    ).fetchone() == (9,)


def test_copying_a_quote_looks_its_mention_up_by_key(db: Any) -> None:
    """#520: it read all mentions each time, so one run would have taken ten hours."""
    db.execute("SET LOCAL enable_seqscan = off")
    # In an almost empty table reading a whole small index can look cheaper; rolled back.
    for (index,) in db.execute(
        "SELECT indexrelid::regclass::text FROM pg_index "
        "WHERE indrelid = 'cmap.mention'::regclass AND NOT indisunique"
    ).fetchall():
        db.execute(f"DROP INDEX {index}")
    plan = "\n".join(
        row[0]
        for row in db.execute(
            f"EXPLAIN {_COPY_MENTION}", {"old": str(uuid.uuid4()), "chunk": str(uuid.uuid4())}
        ).fetchall()
    )
    db.rollback()
    assert "Index Cond: (id = COALESCE(" in plan, plan


def test_readers_give_a_step_only_to_who_may_open_its_document(db: Any) -> None:
    """#2263: past processes in an answer, and ``get_process_flow``."""
    from brain.answer import answer as answer_mod
    from brain.api.mcp_capabilities import get_process_flow

    flow, _ = _seed(db)
    db.execute("UPDATE cmap.process_flow SET scope = 'case' WHERE id = %s", (flow["id"],))
    allowed, stranger = "00000000-0000-4000-8000-000000000001", "00000000-0000-4000-8000-000000000002"

    def answered(employee_id: str | None) -> str:
        token = answer_mod._EMPLOYEE_ID.set(employee_id)
        try:
            return "\n".join(answer_mod._flow_items(None, include_history=True))
        finally:
            answer_mod._EMPLOYEE_ID.reset(token)

    def served() -> tuple[str, list[int]]:
        got = get_process_flow({"flow": flow["id"]})
        return str(got["flow"]), [s["ordinal"] for s in got["steps"]]

    assert "private words" in answered(None)
    named, steps = served()
    assert "Synthetic approval" in named and "private words" in named and steps == [1, 2, 3]
    # Closed directly in the table, so the stored words are still there.
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted', "
        "allowed_employee_ids = ARRAY[%s]::uuid[] WHERE id = %s",
        (allowed, flow["source"]),
    )
    db.commit()
    assert "Synthetic approval" in answered(allowed) and "private words" in answered(allowed)
    for reader in (stranger, None):
        # Step 2 has an open document as proof, but its words are the closed one's.
        given = answered(reader)
        assert "private words" not in given and "Synthetic approval" not in given
        assert "open words" in given
    named, steps = served()
    assert "private words" not in named and "Synthetic approval" not in named and steps == [3]


def test_a_name_only_closed_documents_mention_is_not_served(db: Any) -> None:
    """#2263: ``get_entity_context`` gave its description to anyone."""
    from brain.api.mcp import CapabilityError
    from brain.api.mcp_capabilities import get_entity_context

    flow, _ = _seed(db)
    name = db.execute(
        "UPDATE cmap.entity SET description = 'private words' "
        "WHERE canonical_name = 'Synthetic send' RETURNING id::text"
    ).fetchone()[0]
    db.commit()
    assert "private words" in str(get_entity_context({"entity_id": name}))
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted' WHERE id = %s", (flow["source"],)
    )
    db.commit()
    with pytest.raises(CapabilityError, match="no such entity"):
        get_entity_context({"entity_id": name})
