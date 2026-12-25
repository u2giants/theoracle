"""#2047, owner ruling Q66: an email's own text decides whether its files are read."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx
import pytest
from fixtures.build_office_fixtures import build_xlsx
from test_mail_files import T0, FakeGraph, _message, _reset, _sheet, _spend_cap  # noqa: F401

from brain import decisions
from brain.intake import email_files, message_files
from brain.visibility import upsert_parent_link


def _answer(monkeypatch: pytest.MonkeyPatch, choice: str | Exception) -> list[str]:
    """Stand in for the cheap model; returns the texts it was shown."""
    seen: list[str] = []

    def post(state: str, questions: dict[str, Any], **_: Any) -> dict[str, Any]:
        criteria = questions["attachment"]["criteria"]
        if criteria is email_files.TARGET_CRITERIA:
            return {"answers": {"attachment": {"choice": "covered"}}}
        if criteria in (email_files.REPORT_CRITERIA, email_files.GUIDE_CRITERIA):
            return {"answers": {"attachment": {"choice": "other"}}}
        seen.append(state)
        assert set(criteria) == set(email_files.CRITERIA)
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
    graph = FakeGraph()
    item, row = _message(db, "g-yes", "conv-yes", T0)
    _body(db, item, "Attached is the new booking guide, please follow pages 4 to 6.")
    graph.files["g-yes"] = [("a1", "guide.xlsx", _sheet(1)), ("a2", "tax.xlsx", _sheet(2))]

    def ask(state: str, question: str, criteria: dict[str, str]) -> str:
        assert "booking guide" in state or criteria is email_files.GUIDE_CRITERIA
        if criteria is email_files.CRITERIA:
            assert ".xlsx" not in state  # Q66: the text alone lets a file in
            return email_files.READ
        if criteria in (email_files.REPORT_CRITERIA, email_files.GUIDE_CRITERIA):
            return "other"
        return "covered" if "guide.xlsx" in state else email_files.OTHER_FILE

    monkeypatch.setattr(email_files, "_ask", ask)
    assert _capture(db, graph, row)["ready"] == 1
    assert _downloads(graph) == 2  # the start of the other one was looked at (Q155)
    assert len(storage.objects) == 1
    assert _rows(db) == [
        ("a1", "ready", None),
        ("a2", "gap", "not_relevant:other_file"),
    ]


@pytest.mark.parametrize("reason", ["routine_item", "no_indication", "not_operations"])
def test_any_other_answer_leaves_the_file_unread_with_its_reason(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    _answer(monkeypatch, reason)
    graph = FakeGraph()
    item, row = _message(db, "g-no", "conv-no", T0)
    graph.files["g-no"] = [("a1", "booking guide.xlsx", _sheet(1))]
    counts = _capture(db, graph, row)
    looked = int(reason != "not_operations")  # at its start, for Q155
    assert (counts["ready"], counts["skipped"], _downloads(graph)) == (0, 1, looked)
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
def test_an_empty_text_is_a_no_for_anything_but_a_report(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    seen = _answer(monkeypatch, email_files.READ)
    graph = FakeGraph()
    item, row = _message(db, "g-empty", "conv-empty", T0)
    _body(db, item, text)
    graph.files["g-empty"] = [("a1", "x.xlsx", _sheet(1))]
    assert _capture(db, graph, row)["skipped"] == 1
    assert seen == [] and not storage.objects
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
        for _ in range(4):
            assert message_files.sweep(db, client)["deferred"] == "JudgeUnavailableError"
    assert len(seen) == 4 and _downloads(graph) == 0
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
    _answer(monkeypatch, httpx.ConnectError("down"))
    with pytest.raises(email_files.JudgeUnavailableError):
        _capture(db, graph, row)
    assert _downloads(graph) == 1
    _answer(monkeypatch, "routine_item")
    graph.files["g-old"].append(("a2", "y.xlsx", _sheet(2)))
    _capture(db, graph, row)
    assert _downloads(graph) == 2  # only the new file's start
    assert _rows(db) == [
        ("a1", "ready", None),
        ("a2", "gap", "not_relevant:routine_item"),
    ]


def test_quoted_history_is_not_the_emails_own_text_but_a_forward_is() -> None:
    body = "Thanks!\nFrom: Vendor <v@example.test>\nSent: Monday\nAttached is the packing guide."
    assert email_files.email_text(body, {"subject": "RE: guide"}) == "Thanks!"
    raw = {"subject": "FW: guide", "body": {"content": body}}
    assert "packing guide" in email_files.email_text("Thanks!", raw)


def _stored(db: Any, monkeypatch: pytest.MonkeyPatch, *msgs: str) -> str:
    """One file stored before the check existed, carried by each email in ``msgs``."""
    _answer(monkeypatch, email_files.READ)
    graph = FakeGraph()
    for n, msg in enumerate(msgs):
        item, row = _message(db, msg, f"conv-{msg}", T0 + timedelta(hours=n))
        _body(db, item, f"text of {msg}")
        graph.files[msg] = [(f"a-{msg}", "x.xlsx", _sheet(5))]
        _capture(db, graph, row)
    db.execute(
        f"UPDATE cmap.source_parent_link SET locator = locator - '{email_files.VERDICT}'"
    )
    (source_id,) = db.execute(
        "SELECT id::text FROM cmap.source WHERE origin = 'email'"
    ).fetchone()
    db.commit()
    return source_id


def _steps() -> dict[str, Any]:
    from brain.extract.flat import handle_classify_extract
    from brain.extract.relations import handle_relations
    from brain.read.pipeline import handle_read_source

    return {
        "read_source": handle_read_source,
        "classify_extract": handle_classify_extract,
        "relations": handle_relations,
    }


@pytest.mark.parametrize("step", ["read_source", "classify_extract", "relations"])
def test_a_waiting_file_is_checked_before_every_reading_step(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    source_id = _stored(db, monkeypatch, "w-1")
    seen = _answer(monkeypatch, "routine_item")
    monkeypatch.setattr(
        type(storage), "download", lambda *a: pytest.fail("opened the file")
    )
    for _ in range(2):  # the answer is kept, not asked for again
        _steps()[step]({"id": None, "payload": {"source_id": source_id}})
    assert len(seen) == 1
    assert db.execute(
        "SELECT read_state, read_error FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone() == ("skipped", email_files.SKIPPED)
    assert db.execute(
        "SELECT locator->>'email_file_text' FROM cmap.source_parent_link WHERE source_id = %s",
        (source_id,),
    ).fetchone() == ("routine_item",)


def test_resumed_read_rechecks_an_old_email_wide_approval(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.read import pipeline

    source_id = _stored(db, monkeypatch, "resume")
    db.execute(
        "UPDATE cmap.source_parent_link SET locator = "
        """'{"email_text": "explains_operations"}' WHERE source_id = %s""",
        (source_id,),
    )
    db.commit()
    seen = _answer(monkeypatch, "not_operations")
    monkeypatch.setattr(type(storage), "download", lambda *a: pytest.fail("opened the file"))
    monkeypatch.setattr(pipeline.AttachmentBatch, "collect", lambda *a: pytest.fail("collected"))
    payload = {"source_id": source_id, pipeline.CHECKPOINT: {"results": {}}}
    assert pipeline.handle_read_source({"payload": payload}) is None
    assert len(seen) == 1


def test_a_waiting_file_is_not_read_while_the_model_is_down(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_id = _stored(db, monkeypatch, "d-1")
    _answer(monkeypatch, httpx.ConnectError("down"))
    for step in _steps().values():
        with pytest.raises(email_files.JudgeUnavailableError):
            step({"id": None, "payload": {"source_id": source_id}})
    assert db.execute(
        "SELECT read_state FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone() == ("queued",)


def test_decisions_are_not_drawn_from_a_refused_file(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.extract import decisions as decisions_mod

    source_id = _stored(db, monkeypatch, "e-1")
    db.execute("UPDATE cmap.source SET read_state = 'read' WHERE id = %s", (source_id,))
    db.commit()
    sql = f"SELECT count(*) FROM cmap.source s WHERE {email_files.NOT_REFUSED_SQL}"
    assert db.execute(sql).fetchone() == (1,)  # not judged yet
    db.commit()
    _answer(monkeypatch, "no_indication")
    assert decisions_mod.extract_source(source_id) == {"skipped": True}
    # A file already read stays as it is, and is not queued again.
    assert db.execute(
        "SELECT read_state FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone() == ("read",)
    assert db.execute(sql).fetchone() == (0,)


def test_one_passing_email_or_a_teams_message_is_enough(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_id = _stored(db, monkeypatch, "p-1", "p-2")
    monkeypatch.setattr(
        email_files,
        "judge",
        lambda t: (
            (t.endswith("p-2"), "explains_operations")
            if t.endswith("p-2")
            else (False, "routine_item")
        ),
    )
    assert email_files.may_read(source_id)

    db.execute(
        'UPDATE cmap.source_parent_link SET locator = \'{"email_file_text": "no_text"}\''
    )
    db.commit()
    assert not email_files.may_read(source_id)
    db.execute(
        "UPDATE cmap.source_parent_link SET origin = 'teams_chat' WHERE parent_id LIKE '%%p-1%%'"
    )
    db.commit()
    assert email_files.may_read(source_id)


def test_a_later_email_that_passes_gets_a_skipped_file_read(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    source_id = _stored(db, monkeypatch, "l-1")
    _answer(monkeypatch, "routine_item")
    assert email_files.skip_unless_allowed(source_id)
    db.execute("DELETE FROM cmap.job")
    db.commit()
    _answer(monkeypatch, email_files.READ)
    graph = FakeGraph()
    _, row = _message(db, "l-2", "conv-l2", T0 + timedelta(hours=3))
    graph.files["l-2"] = [("b1", "x.xlsx", _sheet(5))]
    _capture(db, graph, row)
    assert db.execute(
        "SELECT read_state FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone() == ("queued",)
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'read_source'"
    ).fetchone() == (1,)


def test_other_sources_never_ask(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _answer(monkeypatch, "routine_item")
    for origin in (None, "teams_chat", "clickup"):
        (source_id,) = db.execute(
            "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin, "
            "provider_item_type) VALUES ('pdf', 't', 'p', %s, 1, %s, 'attachment') "
            "RETURNING id::text",
            (f"sha-other-{origin}", origin),
        ).fetchone()
        db.commit()
        assert email_files.may_read(source_id)
    assert seen == []


@pytest.mark.parametrize(
    "report",
    [
        "forecast",
        "sales sheet",
        "retailer scorecard",
        "performance report",
        "royalty report",
        "audit report",
    ],
)
def test_business_reports_may_be_read(report: str) -> None:
    """Owner ruling Q111: "Read them all." No other answer may claim one (#2047)."""
    assert report in email_files.CRITERIA[email_files.READ]
    for reason, text in email_files.CRITERIA.items():
        assert reason == email_files.READ or report not in text


@pytest.mark.parametrize("other", ["brand deck", "test report", "packing list"])
def test_other_files_still_need_a_sign(other: str) -> None:
    """Q111 covers business reports only; Q66 still decides the rest."""
    assert other in email_files.CRITERIA["routine_item"]
    assert other not in email_files.CRITERIA[email_files.READ]


def _asked(
    monkeypatch: pytest.MonkeyPatch,
    q66: str,
    target: str = "covered",
    report: str = "other",
    guide: str = "other",
) -> list[tuple[str, str]]:
    """Fixed answers to the four questions; returns what each was shown."""
    seen: list[tuple[str, str]] = []

    def ask(state: str, question: str, criteria: dict[str, str]) -> str:
        kind, choice = {
            id(email_files.CRITERIA): ("q66", q66),
            id(email_files.TARGET_CRITERIA): ("target", target),
            id(email_files.REPORT_CRITERIA): ("report", report),
            id(email_files.GUIDE_CRITERIA): ("guide", guide),
        }[id(criteria)]
        seen.append((kind, state))
        return choice

    monkeypatch.setattr(email_files, "_ask", ask)
    return seen


@pytest.mark.parametrize("text", ["", "see attached"])
def test_a_report_is_known_by_its_subject_and_name(
    monkeypatch: pytest.MonkeyPatch, text: str
) -> None:
    """Q111 (#2047): "SALES - WK13" often stands only in the subject or the name."""
    seen = _asked(monkeypatch, "no_indication", report=email_files.REPORT)
    verdict = email_files.judge_file(text, "SCORECARD.xlsx", "WALMART SALES - WK13")
    assert verdict == (True, email_files.READ)
    assert seen[-1][0] == "report"
    assert "SCORECARD.xlsx" in seen[-1][1] and "WALMART SALES - WK13" in seen[-1][1]


def test_a_partners_guide_is_known_by_its_first_page(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Q155 (#2047): the email says nothing and the name is a scanner's number."""
    seen = _asked(monkeypatch, "no_indication", guide=email_files.GUIDE)
    graph = FakeGraph()
    _, row = _message(db, "g-guide", "conv-guide", T0)
    sheet = build_xlsx([["Vendor manual for imports"], ["Mark every carton on two sides"]])
    graph.files["g-guide"] = [("a1", "2989_001.xlsx", sheet)]
    assert _capture(db, graph, row)["ready"] == 1
    assert "Mark every carton on two sides" in seen[-1][1]


@pytest.mark.parametrize("kind", ["contract", "other"])
def test_a_contract_still_needs_a_sign(monkeypatch: pytest.MonkeyPatch, kind: str) -> None:
    seen = _asked(monkeypatch, "no_indication", guide=kind)
    verdict = email_files.judge_file("", "a.pdf", "VRA", lambda: "Vendor Rebate Agreement")
    assert verdict == (False, email_files.NO_TEXT)
    assert seen[-1][0] == "guide" and "Vendor Rebate Agreement" in seen[-1][1]


def test_a_password_in_the_file_reaches_no_model(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _asked(monkeypatch, "no_indication", guide=email_files.GUIDE)
    monkeypatch.setattr(email_files, "contains_secret", lambda text, _: "pw-made-up" in text)
    for start in ("pw-made-up", "Jane Sample, 123-45-6789"):
        verdict = email_files.judge_file("see attached", "guide.pdf", "", lambda s=start: s)
        assert verdict == (False, "no_indication")
    assert "guide" not in [kind for kind, _ in seen]


def test_a_failed_download_of_the_first_page_is_tried_again(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _asked(monkeypatch, "no_indication", guide=email_files.GUIDE)
    graph = FakeGraph()
    _, row = _message(db, "g-again", "conv-again", T0)
    graph.files["g-again"] = [("a1", "1.xlsx", build_xlsx([["Vendor manual"]]))]
    real = message_files.fetch_bytes

    def broken(client: Any, ref: Any) -> Any:
        raise httpx.ReadTimeout("slow")

    monkeypatch.setattr(message_files, "fetch_bytes", broken)
    monkeypatch.setattr(message_files, "_stop_if_graph_down", lambda *a, **k: None)
    counts = _capture(db, graph, row)
    assert (counts["retry"], counts["ready"]) == (1, 0)
    monkeypatch.setattr(message_files, "fetch_bytes", real)
    assert _capture(db, graph, row)["ready"] == 1


def test_a_stored_file_is_known_by_its_passages(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes) "
        "VALUES ('pdf', 't', 'p', 'sha-start', 1) RETURNING id::text"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}'::jsonb, 'Routing guide', 5)",
        (source,),
    )
    db.commit()
    assert email_files._stored_start(source) == "Routing guide"


@pytest.mark.parametrize("by_hand", [False, True])
def test_a_refused_file_is_judged_again_and_a_yes_lasts(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, by_hand: bool
) -> None:
    def state() -> tuple:
        db.commit()
        return db.execute(
            "SELECT s.read_state, s.read_error, l.locator->>'email_file_text', "
            "l.locator->>'email_file_by_hand' FROM cmap.source s "
            "JOIN cmap.source_parent_link l ON l.source_id = s.id WHERE s.id = %s",
            (source_id,),
        ).fetchone()

    source_id = _stored(db, monkeypatch, "h-1")
    _asked(monkeypatch, "no_indication")
    assert email_files.skip_unless_allowed(source_id)
    refused = ("skipped", email_files.SKIPPED, "no_indication", None)
    assert email_files.judge_again(source_id, write=True) == "no_indication"
    assert state() == refused
    if not by_hand:
        _asked(monkeypatch, "no_indication", guide=email_files.GUIDE)
    assert email_files.judge_again(source_id, by_hand=by_hand) == email_files.READ
    assert state() == refused  # counted only
    db.execute("DELETE FROM cmap.job")
    db.commit()
    email_files.judge_again(source_id, by_hand=by_hand, write=True)
    allowed = ("queued", None, email_files.READ, "true" if by_hand else None)
    assert state() == allowed
    assert db.execute("SELECT kind FROM cmap.job").fetchall() == [("read_source",)]
    # Later looks at the same file and the same email do not take it away.
    _asked(monkeypatch, "no_indication")
    email_files.judge_again(source_id, write=True)
    assert email_files.may_read(source_id) and state() == allowed
    parent = db.execute(
        "SELECT source_id::text, origin, workspace_id, parent_type, parent_id, surface "
        "FROM cmap.source_parent_link"
    ).fetchone()
    keys = ("source_id", "origin", "workspace_id", "parent_type", "parent_id", "surface")
    upsert_parent_link(
        db, **dict(zip(keys, parent, strict=True)), locator={"email_file_text": "no_indication"}
    )
    assert state() == (allowed if by_hand else (*allowed[:2], "no_indication", None))
    assert email_files.may_read(source_id) is by_hand


def test_subject_and_name_count_for_nothing_else(monkeypatch: pytest.MonkeyPatch) -> None:
    """Q66 stays as it is for every other file: the email's own text decides."""
    seen = _asked(monkeypatch, "no_indication")
    verdict = email_files.judge_file("see attached", "booking guide.pdf", "Booking guide")
    assert verdict == (False, "no_indication")
    assert "guide" not in seen[0][1].lower()


def test_an_order_paper_beside_a_guide_is_not_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """One qualifying file must not open every file on the email (#2200)."""
    _asked(monkeypatch, email_files.READ, target=email_files.OTHER_FILE)
    assert email_files.judge_file("Follow the attached guide.", "PO 1.pdf") == (
        False,
        email_files.OTHER_FILE,
    )
    _asked(monkeypatch, email_files.READ, email_files.OTHER_FILE, email_files.REPORT)
    verdict = email_files.judge_file("Follow the attached guide.", "ROYALTY Q1.xlsx")
    assert verdict == (True, email_files.READ)


@pytest.mark.parametrize(
    ("q66", "name"),
    [("no_indication", "image001.png"), ("no_indication", "ATT00001.png"), ("not_operations", "a.xlsx")],
)
def test_no_report_question_for_logos_and_personal_matters(
    monkeypatch: pytest.MonkeyPatch, q66: str, name: str
) -> None:
    seen = _asked(monkeypatch, q66, report=email_files.REPORT)
    assert email_files.judge_file("Thanks!", name, "Forecast") == (False, q66)
    assert [kind for kind, _ in seen] == ["q66"]


def test_a_password_in_the_subject_reaches_no_model(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _asked(monkeypatch, email_files.READ)
    monkeypatch.setattr(email_files, "contains_secret", lambda text, _: "pw-made-up" in text)
    verdict = email_files.judge_file("The guide is attached.", "a.xlsx", "pw-made-up")
    assert verdict == (False, "secret_in_text") and seen == []


def test_an_unclear_match_keeps_the_file() -> None:
    """After a yes only a clearly different file is refused (#2464). "When unsure,
    refuse" once lost carton marking sheets and pictures of rules (#2444, #2492)."""
    question = email_files.TARGET_QUESTION
    keep, refuse = (
        email_files.TARGET_CRITERIA["covered"],
        email_files.TARGET_CRITERIA[email_files.OTHER_FILE],
    )
    assert "clearly a different" in question
    for kept in ("cannot be told", "marking or label sample", "image001.png"):
        assert kept in keep and kept not in refuse
    assert "uncertain" not in refuse and "unsure" not in refuse
