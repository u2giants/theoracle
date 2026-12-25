"""Reports never store a withheld source's words (#2343). Synthetic text."""

from __future__ import annotations

from typing import Any

import pytest
from test_communities import _assign_function, _fake, _seed_function
from test_project import _seed_approval_map

from brain import own_words
from brain.graph.communities import run_communities
from brain.graph.project import run_project

COPY = "Please hold the blue canvas samples for QX-4417 until the new carton size is confirmed."
OWN = "QX-4417: blue samples wait on carton approval."
KEPT = "Licensing reviews every package."


class _Model:
    """Stands in for the rewording model and counts what it is asked."""

    def __init__(self, reply: str = OWN) -> None:
        self.reply = reply
        self.reworded: list[str] = []

    def __call__(self, prompt: str, field: str, _settings: Any) -> str:
        if field == "support":
            return "supported" if self.reply else ""
        self.reworded.append(prompt)
        return self.reply


@pytest.fixture()
def report(db: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """One department whose source holds COPY, and a report writer that repeats it."""
    entities = _seed_approval_map(db)
    function = _seed_function(db, "licensing", "Licensing")
    for entity_id in entities.values():
        _assign_function(db, entity_id, function)
    source = db.execute(
        "SELECT id::text FROM cmap.source WHERE title LIKE '%% proc'"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 1, '{}', %s, 20)",
        (source, f"Hi all. {COPY} Thanks!"),
    )
    db.commit()
    run_project()
    _fake(
        monkeypatch,
        summary=f"{KEPT} {COPY}",
        findings=[
            {"text": COPY, "kind": "rule", "stance": "practice", "source_ids": [source]},
            {"text": KEPT, "kind": "flow", "stance": "practice", "source_ids": [source]},
        ],
    )

    def withhold() -> None:
        db.execute("UPDATE cmap.source SET origin = 'email' WHERE id = %s", (source,))
        db.commit()

    return withhold


def _stored(db: Any) -> str:
    """Every word the reports and their translations hold."""
    db.commit()
    rows = db.execute(
        "SELECT concat_ws(' ', title, report_md, findings::text) FROM cmap.community "
        "UNION ALL SELECT t.text FROM cmap.translation t "
        "JOIN cmap.community c ON c.id = t.ref_id WHERE t.kind = 'community'"
    ).fetchall()
    return "\n".join(str(row[0]) for row in rows)


def _levels(db: Any, text: str) -> set[int]:
    return {
        row[0]
        for row in db.execute(
            "SELECT level FROM cmap.community WHERE findings::text LIKE %s", (f"%{text}%",)
        ).fetchall()
    }


def test_an_open_source_may_still_be_quoted(
    report: Any, db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = _Model()
    monkeypatch.setattr(own_words, "_ask", model)
    run_communities()
    assert COPY in _stored(db)
    assert model.reworded == []


def test_a_new_report_is_put_in_other_words(
    report: Any, db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    report()
    monkeypatch.setattr(own_words, "_ask", _Model())
    stats = run_communities()
    assert "hold the blue canvas" not in _stored(db)
    assert _levels(db, OWN) == _levels(db, KEPT) == {0, 1, 2}
    assert stats["texts_reworded"] > 0


def test_a_stored_report_is_corrected_without_writing_it_again(
    report: Any, db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_communities()
    assert COPY in _stored(db)
    report()
    model = _Model()
    monkeypatch.setattr(own_words, "_ask", model)
    stats = run_communities()
    assert "hold the blue canvas" not in _stored(db)
    assert _levels(db, OWN) == _levels(db, KEPT) == {0, 1, 2}
    assert stats["reports_reused"] == stats["reports"]
    # Only what copied was sent, and the next build finds nothing.
    assert model.reworded and all(COPY in prompt for prompt in model.reworded)
    model.reworded.clear()
    assert run_communities()["texts_reworded"] == 0
    assert model.reworded == []


@pytest.mark.parametrize("reply", ["", COPY, "failed call"])
def test_without_a_usable_reply_the_copy_is_left_out(
    report: Any, db: Any, monkeypatch: pytest.MonkeyPatch, reply: str
) -> None:
    run_communities()
    report()
    if reply == "failed call":

        def refuse(*_: Any, **__: Any) -> None:
            raise RuntimeError("no model")

        monkeypatch.setattr(own_words, "stage_chat", refuse)
    else:
        monkeypatch.setattr(own_words, "_ask", _Model(reply))
    stats = run_communities()
    stored = _stored(db)
    assert "hold the blue canvas" not in stored
    assert KEPT in stored
    # A report that lost text is written again, not kept short.
    assert stats["reports_reused"] < stats["reports"]
    assert stats["texts_reworded"] == 0
    assert 0 < stats["texts_left_out"] < stats["texts_checked"]
    assert stats["stored_texts_seconds"] >= 0
