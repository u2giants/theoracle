"""Passage-backed answers without legacy builders or graph retrieval."""

from typing import Any

import pytest
from test_answer import _direction, _seed_text, answer_env, fake_answer, fake_embeds  # noqa: F401

from brain.answer import answer as answer_mod
from brain.config import get_settings
from brain.embed import vector_literal

pytestmark = pytest.mark.usefixtures("answer_env")

SOP = "Place the sample in a blue tray before concept approval."
MESSAGE = "The warehouse lead inspected the tray before shipping."
OLD = "Place the sample in the old red tray."


def _index(db: Any, text: str, key: str, origin: str | None = None) -> str:
    source_id = _seed_text(db, text, key)
    db.execute(
        "UPDATE cmap.source SET ingest_tier = 'indexed_unextracted', origin = %s WHERE id = %s",
        (origin, source_id),
    )
    chunk = db.execute(
        "UPDATE cmap.chunk SET embedding = %s::vector WHERE source_id = %s RETURNING id::text",
        (vector_literal(_direction(0)), source_id),
    ).fetchone()[0]
    db.commit()
    return chunk


def _must_skip(*_args: Any, **_kwargs: Any) -> None:
    pytest.fail("Off answer called a legacy map retrieval arm")


@pytest.mark.parametrize("mode", ["local", "global"])
@pytest.mark.parametrize("disputed", [False, True])
def test_off_answers_use_verbatim_passages(
    db: Any, monkeypatch: pytest.MonkeyPatch, mode: str, disputed: bool
) -> None:
    monkeypatch.setenv("BRAIN_ANSWER_MAP_MODE", "off")
    get_settings.cache_clear()
    procedure = _index(db, SOP, "procedure")
    if disputed:
        monkeypatch.setattr(answer_mod, "disputed_statements", lambda conn, ids: {procedure: [SOP]})
    _index(db, MESSAGE, "message", "teams_chat")
    for arm in ("_select_entities", "_graph_context", "_in_functions", "_load_reports"):
        monkeypatch.setattr(answer_mod, arm, _must_skip)
    fake_embeds(monkeypatch, {})
    model = fake_answer(monkeypatch)
    cite_quotes = model._local
    paraphrases = {MESSAGE: "The tray was checked by the warehouse lead prior to dispatch"}

    def respond(prompt: str) -> dict[str, Any]:
        payload = cite_quotes(prompt)
        assert {citation["quote"] for citation in payload["citations"]} == {SOP, MESSAGE}
        payload["answer_md"] = " ".join(
            f"{paraphrases.get(cite['quote'], cite['quote'].rstrip('.'))} [{number}]."
            for number, cite in enumerate(payload["citations"], start=1)
        )
        payload["unknowns"] = []
        return payload

    monkeypatch.setattr(model, "_local", respond)
    monkeypatch.setattr(model, "_global", respond)
    actual = answer_mod.answer_question(
        "What does the procedure require, and who inspected the sample tray?", mode, []
    )
    assert {citation["quote"] for citation in actual["citations"]} == {SOP, MESSAGE}
    assert model.prompts
    assert any(answer_mod.DISPUTED_NOTE in prompt for prompt in model.prompts) is disputed
    assert all(answer_mod.OPERATIONAL_PREFIX not in prompt for prompt in model.prompts)
    assert db.execute("SELECT count(*) FROM cmap.mention").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM cmap.relation").fetchone()[0] == 0


@pytest.mark.parametrize("inactive_column", ["valid_to", "retracted_at"])
def test_off_passages_honor_inactive_relations(
    db: Any, monkeypatch: pytest.MonkeyPatch, inactive_column: str
) -> None:
    monkeypatch.setenv("BRAIN_ANSWER_MAP_MODE", "off")
    get_settings.cache_clear()
    _index(db, SOP, "current")
    old_chunk = _index(db, OLD, "old")
    mentions = db.execute(
        "INSERT INTO cmap.mention (chunk_id, entity_type, surface_name, normalized_name, quote) "
        "VALUES (%s, 'Process', 'Sample placement', 'sample placement', %s), "
        "(%s, 'Process', 'Tray placement', 'tray placement', %s) RETURNING id",
        (old_chunk, OLD, old_chunk, OLD),
    ).fetchall()
    db.execute(
        "INSERT INTO cmap.relation (chunk_id, from_mention_id, to_mention_id, "
        "rel_type, description, stance, confidence, quote, " + inactive_column + ") "
        "VALUES (%s, %s, %s, 'precedes', 'Old instruction', 'report', 1, %s, now())",
        (old_chunk, mentions[0][0], mentions[1][0], OLD),
    )
    db.commit()
    fake_embeds(monkeypatch, {})
    model = fake_answer(monkeypatch)
    model.override = {"answer_md": SOP + " [1]", "unknowns": []}
    actual = answer_mod.answer_question("Where should the sample be placed?", "local", [])
    assert [citation["quote"] for citation in actual["citations"]] == [SOP]
    assert model.prompts and all(OLD not in prompt for prompt in model.prompts)

    selected = [{"id": old_chunk, "source_id": "old", "title": "Old", "text": OLD}]
    assert answer_mod._quotes_for(selected, passages_only=True) == []
    assert answer_mod._quotes_for(
        selected, include_history=True, passages_only=True
    )[0]["quote"] == OLD
