"""To-dos made on Teams calls and whether a later call closed them (#520 I7).

Synthetic calls; no live model.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import date
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from brain.config import get_settings
from brain.intake.retract import retract_or_delete_source_data
from brain.meetings import commitments
from brain.meetings.private import ORIGIN

FIRST = "Ann: I will send the spring line sheet by Friday.\nBob: I'll check the case pack."
SECOND = "Ann: The line sheet went out this morning."


@pytest.fixture
def calls(db: Any) -> Iterator[Any]:
    """Add a read call: ``calls(day, text)`` returns its source id."""
    made: list[str] = []
    db.execute("DELETE FROM cmap.transcript_candidate")
    db.commit()

    def add(day: date, text: str) -> str:
        source_id = str(uuid4())
        made.append(source_id)
        db.execute(
            "INSERT INTO cmap.source (id, kind, title, storage_path, sha256, bytes, origin, "
            "effective_date, date_origin, read_state) VALUES "
            "(%s, 'transcript', 'Teams meeting', 'x', %s, 1, %s, %s, 'message_record', 'read')",
            (source_id, source_id, ORIGIN, day),
        )
        db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, 0, '{}', %s, 20)",
            (source_id, text),
        )
        db.execute(
            "INSERT INTO cmap.transcript_candidate "
            "(external_ref, source_kind, raw_text, state, meeting_at, source_id) "
            "VALUES (%s, 'graph', 'x', 'ingested', %s, %s)",
            (source_id, day, source_id),
        )
        db.commit()
        return source_id

    yield add
    db.rollback()
    db.execute("DELETE FROM cmap.transcript_candidate")
    db.execute("DELETE FROM cmap.source WHERE id = ANY(%s::uuid[])", (made,))
    db.commit()


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Answer each call from the words it holds; returns the prompts that were sent."""
    prompts: list[str] = []

    def post(_stage: str, messages: list[dict[str, Any]], _cfg: Any, **_kw: Any) -> Any:
        prompt = messages[0]["content"]
        prompts.append(prompt)
        call = prompt.split("TRANSCRIPT:")[1]
        reply: dict[str, Any] = {"todos": [], "closed": []}
        if "spring line sheet by Friday" in call:
            reply["todos"] = [
                {"what": "Send the spring line sheet", "owner": "Ann", "due": "2026-12-11",
                 "quote": "I will send the spring line sheet by Friday."},
                {"what": "Check the case pack", "owner": "Bob", "due": "soon",
                 "quote": "I'll check the case pack."},
                {"what": "Never said", "owner": "Bob", "due": None, "quote": "I will fly to Mars."},
            ]
        if "went out this morning" in call and "Ann: Send the spring line sheet" in prompt:
            reply["closed"] = [
                {"number": 1, "outcome": "done", "quote": "The line sheet went out this morning."},
                {"number": 2, "outcome": "done", "quote": "The case pack is checked."},
                {"number": 9, "outcome": "done", "quote": "The line sheet went out this morning."},
            ]
        return {"choices": [{"message": {"content": json.dumps(reply)}}]}

    monkeypatch.setattr(commitments, "stage_model", lambda *_a: "some-model")
    monkeypatch.setattr(commitments, "stage_chat", post)
    return prompts


def _states(db: Any, today: date) -> dict[str, str]:
    db.rollback()
    return {r["what"]: r["state"] for r in commitments.list_commitments(db, today)}


def test_action_item_extracted_with_owner(calls: Any, model: list[str], db: Any) -> None:
    calls(date(2026, 12, 7), FIRST)
    counts = commitments.follow_pending(get_settings())
    assert counts == {"todos_opened": 2, "todos_closed": 0, "todos_failed": 0}
    assert "2026-12-07, a Monday" in model[0]
    db.rollback()
    found = commitments.list_commitments(db, date(2026, 12, 8))
    assert [(r["what"], r["owner"], r["due_on"], r["state"]) for r in found] == [
        ("Check the case pack", "Bob", None, "open"),
        ("Send the spring line sheet", "Ann", date(2026, 12, 11), "open"),
    ]
    # A call is read once.
    commitments.follow_pending(get_settings())
    assert len(model) == 1


def test_a_new_copy_of_a_call_is_read_for_to_dos_again(
    calls: Any, model: list[str], db: Any
) -> None:
    day = date(2026, 12, 7)
    old = calls(day, FIRST)
    commitments.follow_pending(get_settings())
    new = calls(day, FIRST)  # the private-talk check stored the call again
    db.execute("DELETE FROM cmap.transcript_candidate WHERE source_id = %s", (new,))
    db.execute(
        "UPDATE cmap.transcript_candidate SET source_id = %s WHERE source_id = %s", (new, old)
    )
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (old,))
    db.commit()
    assert _states(db, day) == {}
    commitments.follow_pending(get_settings())
    assert len(_states(db, day)) == 2
    commitments.follow_pending(get_settings())
    assert len(model) == 2


def test_later_meeting_closes_item(calls: Any, model: list[str], db: Any) -> None:
    calls(date(2026, 12, 14), SECOND)  # stored first, still read second
    calls(date(2026, 12, 7), FIRST)
    counts = commitments.follow_pending(get_settings())
    assert counts == {"todos_opened": 2, "todos_closed": 1, "todos_failed": 0}
    assert "1. (2026-12-07) Ann: Send the spring line sheet" in model[1]
    # Only the one whose closing words are really in the later call.
    assert _states(db, date(2026, 12, 15)) == {"Check the case pack": "open"}


def test_late_arrival_rechecks_closures_without_reopening_todos(
    calls: Any, model: list[str], db: Any
) -> None:
    calls(date(2026, 12, 14), SECOND + "\n" + FIRST)
    assert commitments.follow_pending(get_settings())["todos_opened"] == 2
    calls(date(2026, 12, 7), FIRST)
    assert commitments.follow_pending(get_settings())["todos_opened"] == 2
    assert commitments.follow_pending(get_settings()) == {
        "todos_opened": 0, "todos_closed": 1, "todos_failed": 0,
    }
    assert len(commitments.list_commitments(db, date(2026, 12, 15))) == 3
    commitments.follow_pending(get_settings())
    assert len(model) == 3


def test_older_batch_closes_only_its_own_promise(
    calls: Any, model: list[str], db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls(date(2026, 12, 7), FIRST)
    calls(date(2026, 12, 14), SECOND)
    monkeypatch.setattr(commitments, "MAX_OPEN_SHOWN", 1)
    assert commitments.follow_pending(get_settings())["todos_closed"] == 1
    assert len(model) == 3
    assert _states(db, date(2026, 12, 15)) == {"Check the case pack": "open"}


def test_late_and_quiet_ones_come_first(calls: Any, model: list[str], db: Any) -> None:
    calls(date(2026, 12, 7), FIRST)
    commitments.follow_pending(get_settings())
    assert list(_states(db, date(2026, 12, 21)).items()) == [
        ("Send the spring line sheet", "overdue"),
        ("Check the case pack", "quiet"),
    ]


def test_deleting_the_closing_call_opens_the_item_again(
    calls: Any, model: list[str], db: Any
) -> None:
    calls(date(2026, 12, 7), FIRST)
    later = calls(date(2026, 12, 14), SECOND)
    commitments.follow_pending(get_settings())
    closing = "SELECT count(*) FROM cmap.commitment WHERE closed_quote IS NOT NULL"
    assert db.execute(closing).fetchone() == (1,)
    retract_or_delete_source_data(db, [later], hard_delete=True)
    db.commit()
    assert "Send the spring line sheet" in _states(db, date(2026, 12, 15))
    # The words of the deleted call are gone too (#2263).
    assert db.execute(closing).fetchone() == (0,)


def test_a_failed_reading_is_tried_again(
    calls: Any, model: list[str], db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls(date(2026, 12, 7), FIRST)

    def down(*_a: Any, **_k: Any) -> Any:
        raise commitments.CommitmentError("provider down")

    with monkeypatch.context() as broken:
        broken.setattr(commitments, "stage_chat", down)
        assert commitments.follow_pending(get_settings())["todos_failed"] == 1
    assert commitments.follow_pending(get_settings())["todos_opened"] == 2


@pytest.mark.parametrize("reply", ["", "[]", '{"todos": []}', '{"todos": ["x"], "closed": []}'])
def test_an_unusable_reply_is_an_error(reply: str) -> None:
    with pytest.raises(commitments.CommitmentError):
        commitments._parse(reply)


def test_only_admins_see_the_list_and_never_the_words_of_a_call(
    calls: Any,
    model: list[str],
    client: TestClient,
    user_headers: dict[str, str],
    admin_headers: dict[str, str],
) -> None:
    calls(date(2026, 12, 7), FIRST)
    commitments.follow_pending(get_settings())
    assert client.get("/meetings/commitments", headers=user_headers).status_code == 403
    response = client.get("/meetings/commitments", headers=admin_headers)
    assert response.status_code == 200
    assert {r["owner"] for r in response.json()} == {"Ann", "Bob"}
    assert "I will send" not in response.text
