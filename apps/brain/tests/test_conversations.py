"""#520 H4: the question log, its retention rules, and what is asked most."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from flow_seed import source

from brain import conversations
from brain.api import answer as api_answer


@pytest.fixture()
def ask(monkeypatch: pytest.MonkeyPatch, client: TestClient) -> Any:
    def _ask(question: str, headers: dict[str, str], **result: Any) -> dict[str, Any]:
        reply = {"answer_md": "Because.", "citations": [], "answered": True, **result}
        monkeypatch.setattr(api_answer, "answer_question", lambda *_a, **_k: dict(reply))
        return client.post("/answer", json={"question": question}, headers=headers).json()

    return _ask


def test_question_log_written(db: Any, ask: Any, user_headers: dict[str, str]) -> None:
    src = source(db, "Approval guide")
    function_id = db.execute(
        "INSERT INTO cmap.function (key, name) VALUES ('licensing', 'Licensing') "
        "RETURNING id::text"
    ).fetchone()[0]
    db.commit()
    body = ask(
        "Who approves art?", user_headers, citations=[{"source_id": src, "quote": "x"}],
        functions_consulted=[{"id": function_id, "name": "Licensing"}], supported_share=0.5,
    )
    row = db.execute(
        "SELECT question, answer_md, answered, source_ids::text[], function_ids::text[], "
        "supported_share, gap_id FROM cmap.conversation_turn WHERE id = %s",
        (body["turn_id"],),
    ).fetchone()
    assert row == ("Who approves art?", "Because.", True, [src], [function_id], 0.5, None)


def test_answer_cut_short_is_not_a_gap(db: Any, ask: Any, user_headers: dict[str, str]) -> None:
    body = ask("Why?", user_headers, answered=False, strategies_fired=["graph_timeout"])
    assert "noted" not in body
    assert db.execute("SELECT count(*) FROM cmap.gap").fetchone()[0] == 0


def test_lost_log_never_costs_the_answer(
    ask: Any, user_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_a: Any) -> None:
        raise RuntimeError("down")

    monkeypatch.setattr(api_answer, "record_turn", broken)
    assert ask("Who?", user_headers)["answer_md"] == "Because."


def _asker(db: Any) -> str:
    return db.execute("SELECT employee_id::text FROM cmap.conversation LIMIT 1").fetchone()[0]


def test_answer_is_dropped_with_its_source(
    db: Any, ask: Any, user_headers: dict[str, str]
) -> None:
    src = source(db, "Guide")
    db.commit()
    body = ask("Who?", user_headers, citations=[{"source_id": src}])
    assert len(conversations.history_of(db, body["conversation_id"], _asker(db))) == 2
    db.execute("UPDATE cmap.source SET retracted_at = now() WHERE id = %s", (src,))
    db.commit()
    assert conversations.history_of(db, body["conversation_id"], _asker(db)) == [
        {"role": "user", "content": "Who?"}
    ]
    db.rollback()
    conversations.refresh_unanswered()
    assert db.execute("SELECT answer_md FROM cmap.conversation_turn").fetchone()[0] == ""


def test_clearing_history_removes_only_mine(
    db: Any, ask: Any, client: TestClient, user_headers: dict[str, str],
    admin_headers: dict[str, str],
) -> None:
    ask("Mine?", user_headers, answered=False)
    ask("Shared?", user_headers, answered=False)
    ask("Shared?", admin_headers, answered=False)
    assert client.delete("/conversations", headers=user_headers).json() == {"deleted": 2}
    left = db.execute("SELECT question FROM cmap.conversation_turn").fetchall()
    gaps = db.execute("SELECT question FROM cmap.gap").fetchall()
    assert left == gaps == [("Shared?",)]


def test_what_people_keep_asking(
    ask: Any, client: TestClient, user_headers: dict[str, str], admin_headers: dict[str, str]
) -> None:
    ask("Who approves Disney artwork?", user_headers)
    ask("Who approves the Disney artwork", admin_headers, answered=False)
    ask("When do containers ship?", user_headers)
    assert client.get("/conversations/asked", headers=user_headers).status_code == 403
    asked = client.get("/conversations/asked", headers=admin_headers).json()["asked"]
    assert [(a["times"], a["answered"], a["people"]) for a in asked] == [(2, 1, 2)]


def test_dismissed_question_stays_dismissed(
    db: Any, ask: Any, user_headers: dict[str, str]
) -> None:
    ask("What is for lunch?", user_headers, answered=False)
    db.execute("UPDATE cmap.gap SET state = 'dismissed', closed_at = now()")
    db.commit()
    ask("What is for lunch?", user_headers, answered=False)
    assert db.execute("SELECT state FROM cmap.gap").fetchall() == [("dismissed",)]


def test_viewing_as_an_employee_leaves_no_question(
    db: Any, client: TestClient, user_headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []

    def fake(_question: str, _mode: str, history: Any, **_kw: Any) -> dict[str, Any]:
        seen.append(history)
        return {"answer_md": "?", "citations": [], "answered": False}

    monkeypatch.setattr(api_answer, "answer_question", fake)
    history = [{"role": "user", "content": "Before"}]
    body = client.post(
        "/answer", json={"question": "Who?", "history": history},
        headers={**user_headers, "x-viewing-as": "1"},
    ).json()
    assert "conversation_id" not in body and "noted" not in body
    assert seen == [history]
    for table in ("conversation", "conversation_turn", "gap"):
        assert db.execute(f"SELECT count(*) FROM cmap.{table}").fetchone()[0] == 0


def test_each_asker_is_told_only_when_theirs_can_be_answered(
    db: Any, ask: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch,
    user_headers: dict[str, str], admin_headers: dict[str, str],
) -> None:
    ask("Who signs?", user_headers, answered=False)
    me = _asker(db)
    ask("Who signs?", admin_headers, answered=False)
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


def test_rechecks_stay_in_the_background_and_within_the_days_few(
    db: Any, ask: Any, monkeypatch: pytest.MonkeyPatch, user_headers: dict[str, str],
) -> None:
    for n in range(conversations.RECHECKS_PER_DAY + 2):
        ask(f"Who signs number {n}?", user_headers, answered=False)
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
    db: Any, ask: Any, user_headers: dict[str, str]
) -> None:
    src = source(db, "Numbers")
    db.commit()
    calculation = {"input_sources": [{"source_id": src}], "input_sources_truncated": False}
    body = ask("How many?", user_headers, calculations=[calculation])
    assert len(conversations.history_of(db, body["conversation_id"], _asker(db))) == 2
    db.execute("UPDATE cmap.source SET visibility_scope = 'restricted' WHERE id = %s", (src,))
    db.commit()
    assert len(conversations.history_of(db, body["conversation_id"], _asker(db))) == 1
    # Too many sources to list: nothing could withdraw it later, so it is not kept.
    calculation["input_sources_truncated"] = True
    ask("How many?", user_headers, calculations=[calculation])
    kept = db.execute("SELECT answer_md FROM cmap.conversation_turn ORDER BY created_at")
    assert [r[0] for r in kept.fetchall()] == ["Because.", ""]
