"""#2047, owner ruling Q66: an email's own text decides whether its files are read."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx
import pytest
from test_mail_files import T0, FakeGraph, _message, _reset, _sheet, _spend_cap  # noqa: F401

from brain import decisions
from brain.intake import email_files, message_files


def _answer(monkeypatch: pytest.MonkeyPatch, choice: str | Exception) -> list[str]:
    """Stand in for the cheap model; returns the texts it was shown."""
    seen: list[str] = []

    def post(state: str, questions: dict[str, Any], **_: Any) -> dict[str, Any]:
        seen.append(state)
        assert set(questions["attachment"]["criteria"]) == set(email_files.CRITERIA)
        if isinstance(choice, Exception):
            raise choice
        return {"answers": {"attachment": {"choice": choice}}}

    monkeypatch.setattr(decisions, "decisions_available", lambda settings: True)
    monkeypatch.setattr(decisions, "post_decision", post)
    return seen


def _capture(db: Any, graph: FakeGraph, row: tuple) -> dict[str, int]:
    with graph.client() as client:
        counts = message_files.capture_message(db, client, row)
    db.commit()
    return counts


def _downloads(graph: FakeGraph) -> int:
    return sum(r.url.path.endswith("/$value") for r in graph.requests)


def _rows(db: Any) -> list[tuple]:
    return db.execute(
        "SELECT file_ref, status, gap_reason FROM cmap.message_file ORDER BY file_ref"
    ).fetchall()


def _body(db: Any, item_id: str, text: str) -> None:
    db.execute(
        "UPDATE cmap.intake_item SET body_text = %s WHERE id = %s", (text, item_id)
    )
    db.commit()


def test_the_question_uses_the_owners_condition() -> None:
    assert (
        "the body/text of the email indicates that the attachment contains something that "
        "will help Oracle understand something about the company's operations or business "
        "process"
    ) in email_files.QUESTION


def test_a_text_that_explains_the_work_lets_the_file_be_read(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _answer(monkeypatch, email_files.READ)
    graph = FakeGraph()
    item, row = _message(db, "g-yes", "conv-yes", T0)
    _body(db, item, "Attached is the new booking guide, please follow pages 4 to 6.")
    graph.files["g-yes"] = [("a1", "x.xlsx", _sheet(1)), ("a2", "y.xlsx", _sheet(2))]
    assert _capture(db, graph, row)["ready"] == 2
    assert len(seen) == 1 and "booking guide" in seen[0]  # one question per email
    assert "x.xlsx" not in seen[0]  # the name is not evidence


@pytest.mark.parametrize("reason", ["routine_item", "no_indication", "not_operations"])
def test_any_other_answer_leaves_the_file_unread_with_its_reason(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    _answer(monkeypatch, reason)
    graph = FakeGraph()
    item, row = _message(db, "g-no", "conv-no", T0)
    graph.files["g-no"] = [("a1", "booking guide.xlsx", _sheet(1))]
    counts = _capture(db, graph, row)
    assert (counts["ready"], counts["skipped"], _downloads(graph)) == (0, 1, 0)
    assert _rows(db) == [("a1", "gap", f"not_relevant:{reason}")]
    assert not storage.objects

    # Judged again after a reset, the same file can still be read.
    _answer(monkeypatch, email_files.READ)
    db.execute(
        "UPDATE cmap.intake_item SET files_scanned_at = NULL WHERE id = %s", (item,)
    )
    db.commit()
    with graph.client() as client:
        assert message_files.sweep(db, client)["ready"] == 1


@pytest.mark.parametrize("text", ["", "  \n ", "[cid:image001.png@01D]", "-----"])
def test_an_empty_text_is_a_no_without_asking_the_model(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    seen = _answer(monkeypatch, email_files.READ)
    graph = FakeGraph()
    item, row = _message(db, "g-empty", "conv-empty", T0)
    _body(db, item, text)
    graph.files["g-empty"] = [("a1", "x.xlsx", _sheet(1))]
    assert _capture(db, graph, row)["skipped"] == 1
    assert seen == [] and _downloads(graph) == 0
    assert _rows(db) == [("a1", "gap", "not_relevant:no_text")]


def test_without_an_answer_nothing_is_read_and_the_sweep_stops(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _answer(monkeypatch, httpx.ConnectError("down"))
    graph = FakeGraph()
    for n in range(2):
        _message(db, f"g-{n}", f"conv-{n}", T0 + timedelta(hours=n))
        graph.files[f"g-{n}"] = [(f"a{n}", "x.xlsx", _sheet(n))]
    with graph.client() as client:
        report = message_files.sweep(db, client)
    assert report["deferred"] == "JudgeUnavailableError"
    assert len(seen) == 1 and _downloads(graph) == 0
    # Both emails still wait: nothing is lost.
    assert db.execute(
        "SELECT count(*) FROM cmap.intake_item WHERE files_scanned_at IS NULL"
    ).fetchone() == (2,)
    _answer(monkeypatch, email_files.READ)
    with graph.client() as client:
        assert message_files.sweep(db, client)["ready"] == 2


def test_a_file_already_read_stays_read(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _answer(monkeypatch, email_files.READ)
    graph = FakeGraph()
    _, row = _message(db, "g-old", "conv-old", T0)
    graph.files["g-old"] = [("a1", "x.xlsx", _sheet(1))]
    _capture(db, graph, row)
    _answer(monkeypatch, "routine_item")
    graph.files["g-old"].append(("a2", "y.xlsx", _sheet(2)))
    _capture(db, graph, row)
    assert _rows(db) == [
        ("a1", "ready", None),
        ("a2", "gap", "not_relevant:routine_item"),
    ]


def test_quoted_history_is_not_the_emails_own_text_but_a_forward_is() -> None:
    body = "Thanks!\nFrom: Vendor <v@example.test>\nSent: Monday\nAttached is the packing guide."
    assert email_files.email_text(body, {"subject": "RE: guide"}) == "Thanks!"
    raw = {"subject": "FW: guide", "body": {"content": body}}
    assert "packing guide" in email_files.email_text("Thanks!", raw)
