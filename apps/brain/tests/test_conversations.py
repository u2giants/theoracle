"""#520 H4: the question log, its retention rules, and what is asked most."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from flow_seed import source

from brain import consultant, conversations
from brain.api.deps import current_user
from brain.config import get_settings


@pytest.fixture()
def historical_turn() -> Any:
    """Create a turn as it was recorded before the operational cutover."""
    def record(question: str, headers: dict[str, str], **result: Any) -> dict[str, str]:
        employee = current_user(headers["x-brain-token"], headers["x-user-id"])
        conversation_id = conversations.open_conversation(None, employee.employee_id)
        turn = conversations.record_turn(
            conversation_id, question,
            {"answer_md": "Because.", "citations": [], "answered": True, **result},
        )
        return {"conversation_id": conversation_id, **turn}

    return record


def test_question_log_written(db: Any, historical_turn: Any, user_headers: dict[str, str]) -> None:
    src = source(db, "Approval guide")
    function_id = db.execute(
        "INSERT INTO cmap.function (key, name) VALUES ('licensing', 'Licensing') "
        "RETURNING id::text"
    ).fetchone()[0]
    db.commit()
    body = historical_turn(
        "Who approves art?", user_headers, citations=[{"source_id": src, "quote": "x"}],
        functions_consulted=[{"id": function_id, "name": "Licensing"}], supported_share=0.5,
    )
    row = db.execute(
        "SELECT question, answer_md, answered, source_ids::text[], function_ids::text[], "
        "supported_share, gap_id FROM cmap.conversation_turn WHERE id = %s",
        (body["turn_id"],),
    ).fetchone()
    assert row == ("Who approves art?", "Because.", True, [src], [function_id], 0.5, None)


def test_answer_cut_short_is_not_a_gap(db: Any, historical_turn: Any, user_headers: dict[str, str]) -> None:
    body = historical_turn("Why?", user_headers, answered=False, strategies_fired=["graph_timeout"])
    assert "noted" not in body
    assert db.execute("SELECT count(*) FROM cmap.gap").fetchone()[0] == 0


def _asker(db: Any) -> str:
    return db.execute("SELECT employee_id::text FROM cmap.conversation LIMIT 1").fetchone()[0]


def test_answer_is_dropped_with_its_source(
    db: Any, historical_turn: Any, user_headers: dict[str, str]
) -> None:
    src = source(db, "Guide")
    db.commit()
    body = historical_turn("Who?", user_headers, citations=[{"source_id": src}])
    assert len(conversations.history_of(db, body["conversation_id"], _asker(db))) == 2
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (src,))
    db.commit()
    assert conversations.history_of(db, body["conversation_id"], _asker(db)) == [
        {"role": "user", "content": "Who?"}
    ]
    db.rollback()
    conversations.refresh_unanswered()
    assert db.execute("SELECT answer_md FROM cmap.conversation_turn").fetchone()[0] == ""


def test_frozen_consultant_clears_withdrawn_answers(
    db: Any, historical_turn: Any, user_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    withdrawn = source(db, "Withdrawn guide")
    live = source(db, "Live guide")
    db.commit()
    stale_turn = historical_turn("Who?", user_headers, citations=[{"source_id": withdrawn}])
    live_turn = historical_turn("When?", user_headers, citations=[{"source_id": live}])
    historical_turn("What?", user_headers, answered=False)
    db.execute("UPDATE cmap.conversation_turn SET created_at = now() - interval '21 hours'")
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (withdrawn,))
    db.commit()

    def unexpected_answer(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("the frozen consultant re-asked a legacy question")

    monkeypatch.setattr(conversations, "answer_question", unexpected_answer)
    monkeypatch.setattr(consultant, "STEPS", tuple(step for step in consultant.STEPS if step[0] == "unanswered"))
    with monkeypatch.context() as patch:
        patch.setenv("BRAIN_LEGACY_GRAPHRAG_FROZEN", "true")
        get_settings.cache_clear()
        try:
            consultant.handle_consultant_refresh({})
        finally:
            get_settings.cache_clear()

    assert db.execute(
        "SELECT answer_md FROM cmap.conversation_turn WHERE id = %s", (stale_turn["turn_id"],),
    ).fetchone() == ("",)
    assert db.execute(
        "SELECT answer_md FROM cmap.conversation_turn WHERE id = %s", (live_turn["turn_id"],),
    ).fetchone() == ("Because.",)


def test_clearing_history_removes_only_mine(
    db: Any, historical_turn: Any, client: TestClient, user_headers: dict[str, str],
    admin_headers: dict[str, str],
) -> None:
    historical_turn("Mine?", user_headers, answered=False)
    historical_turn("Shared?", user_headers, answered=False)
    historical_turn("Shared?", admin_headers, answered=False)
    assert client.delete("/conversations", headers=user_headers).json() == {"deleted": 2}
    left = db.execute("SELECT question FROM cmap.conversation_turn").fetchall()
    gaps = db.execute("SELECT question FROM cmap.gap").fetchall()
    assert left == gaps == [("Shared?",)]


def test_what_people_keep_asking(
    historical_turn: Any, client: TestClient, user_headers: dict[str, str], admin_headers: dict[str, str]
) -> None:
    historical_turn("Who approves Disney artwork?", user_headers)
    historical_turn("Who approves the Disney artwork", admin_headers, answered=False)
    historical_turn("When do containers ship?", user_headers)
    assert client.get("/conversations/asked", headers=user_headers).status_code == 403
    asked = client.get("/conversations/asked", headers=admin_headers).json()["asked"]
    assert [(a["times"], a["answered"], a["people"]) for a in asked] == [(2, 1, 2)]


def test_dismissed_question_stays_dismissed(
    db: Any, historical_turn: Any, client: TestClient, user_headers: dict[str, str],
    admin_headers: dict[str, str],
) -> None:
    historical_turn("What is for lunch?", user_headers, answered=False)
    assert not client.get("/coverage", headers=user_headers).json()["gaps"]
    assert [
        gap["kind"] for gap in client.get("/coverage", headers=admin_headers).json()["gaps"]
    ] == ["unanswered_question"]
    db.execute("UPDATE cmap.gap SET state = 'dismissed', closed_at = now()")
    db.commit()
    historical_turn("What is for lunch?", user_headers, answered=False)
    assert db.execute("SELECT state FROM cmap.gap").fetchall() == [("dismissed",)]


def test_historical_conversation_cannot_be_opened_by_another_employee(
    db: Any, historical_turn: Any, user_headers: dict[str, str], admin_headers: dict[str, str],
) -> None:
    turn = historical_turn("Who approves artwork?", user_headers)
    old_id = turn["conversation_id"]
    owner = _asker(db)
    other = current_user(admin_headers["x-brain-token"], admin_headers["x-user-id"]).employee_id
    assert conversations.open_conversation(old_id, owner) == old_id
    new_id = conversations.open_conversation(old_id, other)
    assert new_id != old_id
    assert conversations.history_of(db, new_id, other) == []


def test_each_asker_is_told_only_when_theirs_can_be_answered(
    db: Any, historical_turn: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch,
    user_headers: dict[str, str], admin_headers: dict[str, str],
) -> None:
    historical_turn("Who signs?", user_headers, answered=False)
    me = _asker(db)
    historical_turn("Who signs?", admin_headers, answered=False)
    db.execute("UPDATE cmap.conversation_turn SET created_at = now() - interval '2 days'")
    db.commit()
    monkeypatch.setattr(
        conversations, "answer_question",
        lambda *_a, employee_id, **_k: {"answered": employee_id == me},
    )
    assert conversations.refresh_unanswered() == {"asked_again": 2, "answered": 1}

    def ready(headers: dict[str, str]) -> int:
        return len(client.get("/conversations/answerable", headers=headers).json()["questions"])

    assert (ready(user_headers), ready(admin_headers)) == (1, 0)
    assert db.execute("SELECT state FROM cmap.gap").fetchall() == [("open",)]
    (turn,) = client.get("/conversations/answerable", headers=user_headers).json()["questions"]
    seen = f"/conversations/turns/{turn['turn_id']}/seen"
    assert client.post(seen, headers=admin_headers).status_code == 404
    assert client.post(seen, headers=user_headers).status_code == 200
    assert ready(user_headers) == 0


def test_rechecks_stay_in_the_background_and_within_the_days_few(
    db: Any, historical_turn: Any, monkeypatch: pytest.MonkeyPatch, user_headers: dict[str, str],
) -> None:
    for n in range(conversations.RECHECKS_PER_DAY + 2):
        historical_turn(f"Who signs number {n}?", user_headers, answered=False)
    db.execute("UPDATE cmap.conversation_turn SET created_at = now() - interval '2 days'")
    db.commit()
    surfaces: list[str] = []

    def failing(*_a: Any, surface: str, **_k: Any) -> dict[str, Any]:
        surfaces.append(surface)
        raise RuntimeError("no model")

    monkeypatch.setattr(conversations, "answer_question", failing)
    with pytest.raises(RuntimeError):
        conversations.refresh_unanswered()

    def slow(*_a: Any, surface: str, **_k: Any) -> dict[str, Any]:
        surfaces.append(surface)
        clock[0] += conversations.RECHECK_SECONDS
        return {"answered": False}

    clock = [0.0]
    monkeypatch.setattr(conversations, "answer_question", slow)
    with monkeypatch.context() as patch:
        patch.setattr(conversations.time, "monotonic", lambda: clock[0])
        assert conversations.refresh_unanswered()["asked_again"] == 1
    monkeypatch.setattr(conversations, "RECHECK_SECONDS", 1e9)
    conversations.refresh_unanswered()
    assert conversations.refresh_unanswered()["asked_again"] == 0
    assert len(surfaces) == conversations.RECHECKS_PER_DAY
    assert not {"web", "mcp"} & set(surfaces)


def test_answer_is_withheld_once_its_reader_loses_a_source(
    db: Any, historical_turn: Any, user_headers: dict[str, str]
) -> None:
    src = source(db, "Numbers")
    db.commit()
    calculation = {"input_sources": [{"source_id": src}], "input_sources_truncated": False}
    body = historical_turn("How many?", user_headers, calculations=[calculation])
    assert len(conversations.history_of(db, body["conversation_id"], _asker(db))) == 2
    db.execute("UPDATE cmap.source SET visibility_scope = 'restricted' WHERE id = %s", (src,))
    db.commit()
    assert len(conversations.history_of(db, body["conversation_id"], _asker(db))) == 1
    # Too many sources to list: nothing could withdraw it later, so it is not kept.
    calculation["input_sources_truncated"] = True
    historical_turn("How many?", user_headers, calculations=[calculation])
    kept = db.execute("SELECT answer_md FROM cmap.conversation_turn ORDER BY created_at")
    assert [r[0] for r in kept.fetchall()] == ["Because.", ""]
