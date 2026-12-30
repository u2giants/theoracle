"""Private talk and pay are kept out of report text (Q126, Q157, #1921)."""

from __future__ import annotations

import json
import re
from typing import Any

import pytest

from brain.graph import communities
from brain.intake import private_papers, private_talk, report_check

BAD = "Chris was let go."
PAY = "Jordan charges $40 per artwork."
FINE = "The factory ships framed canvas."


@pytest.fixture()
def model(db: Any, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A stand-in for both questions: it marks ``BAD`` lines and calls ``PAY`` a bill."""
    db.execute("DELETE FROM cmap.private_check")
    db.commit()
    asked: list[str] = []

    def lines(cfg: Any, question: private_talk.Question) -> tuple[dict[int, str], float]:
        asked.append(question.prompt)
        marked = re.findall(r"^\[(\d+)\] Report: .*let go", question.prompt, re.MULTILINE)
        return {int(n): "job" for n in marked}, 0.001

    def paper(text: str, criteria: dict[str, str], *args: Any) -> str:
        assert "person_work_bill" in criteria
        return "person_work_bill" if "Jordan" in text else private_papers.BUSINESS

    monkeypatch.setattr(private_talk, "_ask", lines)
    monkeypatch.setattr(private_papers, "_ask", paper)
    monkeypatch.setattr(report_check, "stage_model", lambda cfg, seat: "stand-in")
    return asked


def _report(summary: str = FINE, *findings: str) -> dict[str, Any]:
    return {
        "title": "Area",
        "title_en": "",
        "summary": summary,
        "summary_en": "",
        "findings": [{"text": t, "source_ids": []} for t in findings],
        "open_questions": [],
    }


def test_a_failing_finding_is_left_out_and_the_rest_stays(db: Any, model: list[str]) -> None:
    report = _report(FINE, FINE, BAD, PAY, "POP earns $5 on each order.")
    report["open_questions"] = [BAD, "Who approves samples?"]
    assert report_check.scrub(report) is True
    assert [f["text"] for f in report["findings"]] == [FINE, "POP earns $5 on each order."]
    assert report["open_questions"] == ["Who approves samples?"]


def test_a_report_that_cannot_stand_is_written_once_more(db: Any, model: list[str]) -> None:
    stats = {"reports_rewritten_private": 0, "reports_refused_private": 0}
    again: list[int] = []

    def rewrite(index: int) -> dict[str, Any]:
        again.append(index)
        return _report(FINE if index == 1 else BAD)

    out = communities._kept_out([_report(FINE), _report(BAD), _report(PAY), None], rewrite, stats)
    assert [r and r["summary"] for r in out] == [FINE, FINE, None, None]
    assert again == [1, 2]
    assert stats == {"reports_rewritten_private": 2, "reports_refused_private": 1}


def test_nothing_is_stored_unchecked(db: Any, model: list[str], monkeypatch: Any) -> None:
    monkeypatch.setattr(report_check.private_reports, "_money_left", lambda *a: False)
    assert report_check.scrub(_report()) is None
    assert model == []


def _stored(db: Any, level: int, summary: str, *findings: str) -> str:
    report = _report(summary, *findings)
    row = db.execute(
        "INSERT INTO cmap.community (level, title, report_md, findings, entity_ids, "
        "graph_version, content_hash, source_ids) "
        "VALUES (%s, 'Area', %s, %s, '{}', 1, 'h', '{}') RETURNING id::text",
        (level, communities._report_md(report), json.dumps(report["findings"])),
    ).fetchone()[0]
    db.commit()
    return row


def test_stored_reports_are_counted_then_cut_or_blanked(db: Any, model: list[str]) -> None:
    cut = _stored(db, 0, FINE, FINE, BAD)
    blank = _stored(db, 0, BAD, FINE)
    counted = report_check.check_stored(False)
    assert counted["reports"] == 2 and counted["questions"] == 2
    assert model == []

    found = report_check.check_stored(True)
    assert (found["cut"], found["blanked"]) == (1, 1)
    md, findings = db.execute(
        "SELECT report_md, findings FROM cmap.community WHERE id = %s::uuid", (cut,)
    ).fetchone()
    assert BAD not in md and FINE in md and [f["text"] for f in findings] == [FINE]
    assert db.execute(
        "SELECT report_md, incomplete FROM cmap.community WHERE id = %s::uuid", (blank,)
    ).fetchone() == (None, True)
    # The cut text is new, so it is asked about once; after that nothing is paid.
    assert report_check.check_stored(True)["kept"] == 1
    asked = len(model)
    assert report_check.check_stored(True)["kept"] == 1 and len(model) == asked


def test_the_small_question_is_new_each_time_and_booked_like_the_check(
    db: Any, model: list[str], monkeypatch: Any
) -> None:
    assert report_check.can_ask() and report_check.can_ask()
    assert len(set(model)) == 2  # no kept answer can stand in for asking
    assert db.execute(
        "SELECT count(*), sum(usd)::float FROM cmap.private_check "
        "WHERE NOT stored AND rule = 'private'"
    ).fetchone() == (2, pytest.approx(0.002))
    monkeypatch.setattr(report_check.private_reports, "_money_left", lambda *a: False)
    assert not report_check.can_ask()
    assert len(model) == 2


def test_a_report_that_could_not_be_asked_is_not_counted_as_refused(
    db: Any, model: list[str], monkeypatch: Any
) -> None:
    stats = {"reports_rewritten_private": 0, "reports_refused_private": 0, "reports_not_asked": 0}
    monkeypatch.setattr(report_check.private_reports, "_money_left", lambda *a: False)
    again: list[int] = []

    out = communities._kept_out([_report()], lambda i: again.append(i), stats)

    assert out == [None] and again == []
    assert stats == {
        "reports_rewritten_private": 0,
        "reports_refused_private": 0,
        "reports_not_asked": 1,
    }


@pytest.mark.parametrize("name", ["QUESTION", "SSN", "PAY_CUE", "_AMOUNT"])
def test_a_tightened_pay_rule_expires_a_saved_approval(name: str, monkeypatch: Any) -> None:
    passage = ["Decision: Ship by rail", "Freight goes by rail."]
    before = report_check._passage_key(passage)
    where = report_check if name == "_AMOUNT" else private_papers
    old = getattr(where, name)
    new = old + " Also no pay." if isinstance(old, str) else re.compile(old.pattern + "|wage", old.flags)
    monkeypatch.setattr(where, name, new)
    assert report_check._passage_key(passage) != before
