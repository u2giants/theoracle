"""A passage's business area is asked with its kind, before the costly reading (#3115)."""

from __future__ import annotations

from typing import Any

import pytest

from brain import function_assign
from brain.config import get_settings
from brain.extract import flat

FUNCTIONS = [
    {"id": "1", "key": "licensing", "name": "Licensing", "description": "Approvals.", "aliases": []},
    {"id": "2", "key": "sampling", "name": "Sampling", "description": "Samples.", "aliases": []},
]
TEXT = "Dana approves the sample."


@pytest.fixture()
def order(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """What was asked, in order: the decision questions, then the reading."""
    asked: list[Any] = []

    def decide(_text: str, questions: dict[str, Any], **_k: Any) -> dict[str, Any]:
        asked.append(sorted(questions))
        answers: dict[str, Any] = {
            "passage_kind": {"choice": "process", "probabilities": {"process": 0.9}}
        }
        if function_assign.AREA in questions:
            answers[function_assign.AREA] = {"probabilities": {"licensing": 0.7, "sampling": 0.2}}
        return {"answers": answers}

    def read(_messages: Any, _settings: Any) -> dict[str, Any]:
        asked.append("reading")
        return {"choices": [{"message": {"content": '{"entities": []}'}}]}

    monkeypatch.setattr(flat, "decisions_available", lambda _s: True)
    monkeypatch.setattr(flat, "decision_model", lambda _s: "test/decision")
    monkeypatch.setattr(flat, "post_decision", decide)
    monkeypatch.setattr(flat, "_post_chat", read)
    return asked


def _counters(functions: list[dict[str, Any]]) -> flat._CallCounters:
    counters = flat._CallCounters(get_settings())
    counters.functions = functions
    return counters


def test_one_request_gives_kind_and_area_before_the_reading(order: list[Any]) -> None:
    outcome = flat._process_chunk("c1", TEXT, _counters(FUNCTIONS), None)
    assert order == [["passage_kind", "primary_function"], "reading"]
    assert outcome.passage_kind == "process"
    assert outcome.area == ({"licensing": 0.7, "sampling": 0.2}, "test/decision")


def test_a_clickup_header_and_a_fixed_rule_are_not_asked(order: list[Any]) -> None:
    counters = _counters(FUNCTIONS)
    counters.header_id = "c1"
    assert flat._process_chunk("c1", TEXT, counters, None).area is None
    assert flat._process_chunk("c2", TEXT, _counters([]), None).area is None
    assert order == [["passage_kind"], "reading"] * 2


def test_an_unusable_area_leaves_the_kind_and_the_reading(
    order: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    kind = {"choice": "process", "probabilities": {"process": 0.9}}
    monkeypatch.setattr(
        flat, "post_decision", lambda *_a, **_k: {"answers": {"passage_kind": kind}}
    )
    outcome = flat._process_chunk("c1", TEXT, _counters(FUNCTIONS), None)
    assert (outcome.passage_kind, outcome.area, order) == ("process", None, ["reading"])


def test_the_area_is_asked_in_the_words_of_function_assign() -> None:
    question = function_assign.area_question(FUNCTIONS)["primary_function"]
    assert question["instructions"] == (
        "Pick the business function most relevant to this passage."
    )
    assert question["criteria"] == function_assign.decision_function_criteria(FUNCTIONS)


def test_the_stored_area_is_not_asked_again_and_keeps_an_admins_choice(db: Any) -> None:
    source = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, department_hint) "
        "VALUES ('text', 'Area test', 'test/area', 'area-before-reading', 1, 'Sampling') "
        "RETURNING id::text"
    ).fetchone()[0]
    chunk = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}', %s, 5) RETURNING id::text",
        (source, TEXT),
    ).fetchone()[0]
    for key, name in (("licensing", "Licensing"), ("sampling", "Sampling")):
        db.execute(
            "INSERT INTO cmap.function (key, name, description) VALUES (%s, %s, %s) "
            "ON CONFLICT (key) DO UPDATE SET active = true",
            (key, name, name),
        )
    functions = function_assign.functions_to_ask(db, source)
    known = {f["key"]: f["id"] for f in functions}
    db.execute(
        "INSERT INTO cmap.chunk_function (chunk_id, function_id, weight, origin) "
        "VALUES (%s, %s, 1.0, 'admin')",
        (chunk, known["licensing"]),
    )
    function_assign.write_area(
        db, chunk, {"licensing": 0.7, "sampling": 0.2}, "test/decision", functions, get_settings()
    )
    rows = db.execute(
        "SELECT f.key, cf.weight, cf.origin FROM cmap.chunk_function cf "
        "JOIN cmap.function f ON f.id = cf.function_id WHERE cf.chunk_id = %s ORDER BY f.key",
        (chunk,),
    ).fetchall()
    # The department hint lifts the weak weight, as in the job.
    assert [tuple(row) for row in rows] == [("licensing", 1.0, "admin"), ("sampling", 0.5, "auto")]
    prompt = function_assign.function_assign_prompt_hash()
    assert function_assign._pending_chunks_for_sources(db, prompt, [source]) == []
    db.rollback()
