"""A decision model looks first at private talk; Ember reads what is not a clear no.

Every line here is invented.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from brain.config import get_settings
from brain.intake import first_look, private_reports, private_talk
from tests.test_private_talk import PRIVATE, asked  # noqa: F401  (fixture)

BUSINESS = "PO 4471 ships Friday."


@pytest.fixture()
def looks(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The look answers ``p``; ``sent`` holds what it was shown, ``noted`` what was recorded."""
    state: dict[str, Any] = {"p": 0.01, "sent": [], "noted": [], "provider": {"zdr": True}}

    def post(text: str, questions: dict[str, Any], *, before_send: Any, **_k: Any) -> dict[str, Any]:
        before_send({"provider": state["provider"]})
        state["sent"].append((text, questions["q"]["instructions"]))
        if isinstance(state["p"], Exception):
            raise state["p"]
        return {
            "answers": {"q": {"probabilities": {"yes": state["p"]}}},
            "usage": {"cost": 0.00002},
        }

    monkeypatch.setattr(first_look, "decision_model", lambda _cfg: "liquid/d1.3-ultra")
    monkeypatch.setattr(first_look, "decisions_available", lambda _cfg: True)
    monkeypatch.setattr(first_look, "post_decision", post)
    monkeypatch.setattr(first_look, "REREAD", 10**10)  # practically never
    monkeypatch.setattr(first_look, "_note", lambda *a: state["noted"].append(a))
    return state


def _question(*texts: str, origin: str = "email") -> private_talk.Question:
    turns = [{"speaker": "Kim", "text": t, "timestamp": ""} for t in texts]
    return private_talk.questions(turns, origin)[0]


def test_a_clear_no_is_not_read_by_ember(looks: dict[str, Any], asked: list[str]) -> None:  # noqa: F811
    question = _question(BUSINESS)
    marks, usd = private_talk._ask(get_settings(), question)
    assert (marks, usd, asked) == ({}, 0.00002, [])
    ask = "Is any of the lines [0] to [0] private? The other lines are context."
    assert looks["sent"] == [("[0] Kim: " + BUSINESS, ask)]
    assert looks["noted"] == [(question.sha, "message", 0.01, None)]


@pytest.mark.parametrize("said", [0.05, 0.9, None, "no", RuntimeError("down")])
def test_ember_reads_whatever_is_not_a_clear_no(
    looks: dict[str, Any], asked: list[str], said: Any  # noqa: F811
) -> None:
    looks["p"] = said
    marks, _ = private_talk._ask(get_settings(), _question(BUSINESS, PRIVATE))
    assert marks == {1: "health"}
    assert len(asked) == 1 and not looks["noted"]


def test_nothing_is_sent_to_a_host_that_may_keep_it(
    looks: dict[str, Any], asked: list[str]  # noqa: F811
) -> None:
    looks["provider"] = {}
    assert private_talk._ask(get_settings(), _question(PRIVATE))[0] == {0: "health"}
    assert not looks["sent"]


def test_untested_questions_and_models_and_passwords_skip_the_look(
    looks: dict[str, Any], asked: list[str], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    cfg = get_settings()
    for word in ("password", "pass word", "contraseña", "口令", "PIN", "登录"):
        private_talk._ask(cfg, _question(f"The {word} is in the safe."))
    assert len(asked) == 6
    private_talk._ask(cfg, _question(BUSINESS, origin="report"))
    monkeypatch.setattr(first_look, "decision_model", lambda _cfg: "liquid/d2")
    private_talk._ask(cfg, _question(BUSINESS))
    assert not looks["sent"] and len(asked) == 8


def test_a_share_of_the_clear_answers_is_read_again_and_a_miss_counts(
    looks: dict[str, Any], asked: list[str], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    monkeypatch.setattr(first_look, "REREAD", 1)
    question = _question(PRIVATE)
    marks, usd = private_talk._ask(get_settings(), question)
    assert marks == {0: "health"}
    assert usd == pytest.approx(0.00102)
    assert looks["noted"] == [(question.sha, "message", 0.01, 1)]


@pytest.mark.parametrize("error", [private_talk.PrivateTalkError, private_talk.UnusableReplyError])
def test_a_reread_that_fails_is_the_same_error_as_without_the_look(
    looks: dict[str, Any], monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    def down(*_a: Any, **_k: Any) -> Any:
        raise error("down")

    monkeypatch.setattr(first_look, "REREAD", 1)
    monkeypatch.setattr(private_talk, "_ask_seat", down)
    monkeypatch.setattr(private_reports, "names", down)
    monkeypatch.setattr(private_reports, "_cached", lambda _parts, _stored, ask: ask()[0])
    with pytest.raises(error):
        private_talk._ask(get_settings(), _question(BUSINESS))
    with pytest.raises(error):
        private_reports._asked(get_settings(), [BUSINESS], [PRIVATE], False)
    assert len(looks["sent"]) == 2 and not looks["noted"]


def test_an_answer_that_cannot_be_put_on_record_is_read_by_ember(
    looks: dict[str, Any], asked: list[str], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    def broken(*_a: Any) -> None:
        raise RuntimeError("no database")

    monkeypatch.setattr(first_look, "_note", broken)
    assert private_talk._ask(get_settings(), _question(PRIVATE))[0] == {0: "health"}


def test_a_report_is_looked_at_first_only_for_private_lines(
    looks: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    read: list[Path] = []

    def names(_cfg: Any, _report: Any, _lines: Any, path: Path) -> tuple[list[tuple[int, int]], float]:
        read.append(path)
        return [(0, 0)], 0.001

    monkeypatch.setattr(private_reports, "names", names)
    monkeypatch.setattr(private_reports, "_cached", lambda _parts, _stored, ask: ask()[0])
    cfg = get_settings()
    assert private_reports._asked(cfg, [BUSINESS], [PRIVATE], False) == []
    assert looks["sent"][0][0] == (
        f"REMOVED LINES (private talk):\n{PRIVATE}\n\nREPORT LINES:\n{BUSINESS}"
    )
    looks["p"] = 0.02
    assert private_reports._asked(cfg, [BUSINESS], [PRIVATE], False) == [(0, 0)]
    deleted = private_reports.DELETED_PATH
    assert private_reports._asked(cfg, [BUSINESS], [PRIVATE], False, deleted) == [(0, 0)]
    assert read == [private_reports.PROMPT_PATH, deleted] and len(looks["sent"]) == 2


@pytest.mark.parametrize("cleared", [False, True])
def test_lines_of_a_source_closed_as_private_get_no_first_look(
    looks: dict[str, Any], monkeypatch: pytest.MonkeyPatch, cleared: bool
) -> None:
    kept: list[list[str]] = []

    def cached(parts: list[str], _stored: bool, ask: Any) -> Any:
        kept.append(parts)
        return ask()[0]

    monkeypatch.setattr(private_reports, "names", lambda *_a: ([(1, 0)], 0.001))
    monkeypatch.setattr(private_reports, "_cached", cached)
    monkeypatch.setattr(first_look, "cleared", lambda _sha: cleared)
    paper = "The licence for the Harbor line ends in March."
    body = ["That licence runs out in the spring."]
    left = private_reports._judged(
        get_settings(), ["Title"], body, [paper], False, whole=frozenset([paper])
    )
    assert left == body and kept and looks["sent"] == []
    # A clear no kept from before the source was closed is not taken either.
    assert all((parts[-1] == "closed") is cleared for parts in kept)


def test_a_clear_no_is_on_record_without_text(db: Any) -> None:
    assert not first_look.cleared("cd" * 32)
    first_look._note("cd" * 32, first_look.REPORT, 0.01, None)
    assert first_look.cleared("cd" * 32)
    sha = "ab" * 32
    first_look._note(sha, first_look.REPORT, 0.0123456, 2)
    row = db.execute(
        "SELECT marks, usd FROM cmap.private_check WHERE rule = 'first_look' "
        "AND question_sha256 = encode(sha256(convert_to(%s, 'UTF8')), 'hex')",
        (f"first_look:{sha}",),
    ).fetchone()
    assert row == ({"kind": "report", "p": 0.01235, "found": 2}, 0)
    assert not first_look.cleared(sha)
    db.execute("DELETE FROM cmap.private_check WHERE rule = 'first_look'")
    db.commit()
