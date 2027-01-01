"""A passage is sorted into its business area before the costly reading (#3115)."""

from __future__ import annotations

from typing import Any

import pytest

from brain import function_assign
from brain.config import get_settings
from brain.extract import flat

TEXT = "Dana approves the sample."


@pytest.fixture()
def source(db: Any) -> Any:
    """A source with one passage, and the two functions it may belong to."""
    row = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, department_hint) "
        "VALUES ('text', 'Area test', 'test/area', 'area-before-reading', 1, 'Sampling') "
        "RETURNING id::text"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}', %s, 5)",
        (row, TEXT),
    )
    for key, name in (("licensing", "Licensing"), ("sampling", "Sampling")):
        db.execute(
            "INSERT INTO cmap.function (key, name, description) VALUES (%s, %s, %s) "
            "ON CONFLICT (key) DO UPDATE SET active = true",
            (key, name, name),
        )
    db.commit()
    yield row
    db.rollback()
    db.execute("DELETE FROM cmap.source WHERE id = %s", (row,))
    db.commit()


def test_the_area_is_kept_when_the_reading_fails_and_the_passage_stays_unread(
    db: Any, source: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[Any] = []

    def decide(_text: str, questions: dict[str, Any], **_k: Any) -> dict[str, Any]:
        asked.append(list(questions))
        return {
            "answers": {"primary_function": {"probabilities": {"licensing": 0.75, "sampling": 0.25}}}
        }

    def refused(*_a: Any, **_k: Any) -> None:
        asked.append("reading")
        raise flat.FlatError("the reading failed")

    monkeypatch.setattr(function_assign, "decisions_available", lambda _s: True)
    monkeypatch.setattr(function_assign, "post_decision", decide)
    monkeypatch.setattr(flat, "_process_chunk", refused)
    monkeypatch.setattr(flat, "with_retries", lambda call, *_a, **_k: call())
    for _ in range(2):  # the second time the area is already there
        with pytest.raises(flat.FlatError):
            flat.handle_classify_extract({"payload": {"source_id": source}})
    assert asked == [["primary_function"], "reading", "reading"]
    db.commit()
    areas = db.execute(
        "SELECT f.key, cf.weight FROM cmap.chunk_function cf "
        "JOIN cmap.function f ON f.id = cf.function_id "
        "JOIN cmap.chunk c ON c.id = cf.chunk_id WHERE c.source_id = %s",
        (source,),
    ).fetchall()
    # The department hint lifts the weak weight, as in the job.
    assert dict(areas) == {"licensing": 0.75, "sampling": 0.5}
    prompt = function_assign.function_assign_prompt_hash()
    assert function_assign._pending_chunks_for_sources(db, prompt, [source]) == []
    done, _ = flat._load_done_state(
        [db.execute("SELECT id::text FROM cmap.chunk WHERE source_id = %s", (source,)).fetchone()[0]]
    )
    assert not done


def test_a_failed_sorting_never_stops_the_reading(monkeypatch: pytest.MonkeyPatch) -> None:
    def down() -> None:
        raise RuntimeError("no connection")

    monkeypatch.setattr(function_assign, "decisions_available", lambda _s: True)
    monkeypatch.setattr(function_assign, "get_pool", down)
    function_assign.sort_passage("c1", [{"id": "1", "key": "licensing"}], get_settings())
