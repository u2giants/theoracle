"""A report that used a conversation now cut waits and is asked about the cut lines (#1921).

Every line here is invented.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import pytest

from brain.api import map as map_api
from brain.config import get_settings
from brain.db import get_pool, insert_job
from brain.intake import ingest, private_reports
from brain.intake.private_talk import PrivateTalkError
from brain.intake.retract import retract_intake_item, retract_or_delete_source_data
from brain.visibility import close_private_paper
from tests.conftest import reseed
from tests.test_intake_screen import T0
from tests.test_private_talk import PRIVATE, _since, asked, chat  # noqa: F401  (fixtures)
from tests.test_removed_mail_reports import _other_source

ORDINARY = "PO 4471 ships Friday."
# The same fact as PRIVATE, without the word that made it private.
RETOLD = "Pat is away for some weeks."


def _told(tells: Any) -> dict[str, Any]:
    return {"choices": [{"message": {"content": json.dumps({"tells": tells})}}]}


def _named(prompt: str, says: Any, **quotes: Any) -> dict[str, Any]:
    """A reply that names the shown report lines ``says`` picks.

    Each is quoted whole from both sides; ``quotes`` replaces or (None) drops one.
    """
    if "\nREMOVED SENTENCE:\n" in prompt:  # the confirming question about a named line
        return _told(True)
    removed = prompt.split("\nREMOVED LINES:\n")[1].split("\n")[1].split("] ", 1)[1]
    shown = prompt.split("\nREPORT LINES:\n")[1].split("\n")
    found = []
    for line in shown:
        if not line.startswith("[") or not says(line):
            continue
        number, text = line[1:].split("] ", 1)
        one = {"line": int(number), "removed": 1, "private": removed, "repeats": text} | quotes
        found.append({k: v for k, v in one.items() if v is not None})
    return {"choices": [{"message": {"content": json.dumps({"found": found})}}]}


@pytest.fixture()
def judge(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A model that knows the retold fact; the questions it was sent."""
    prompts: list[str] = []

    def chat_(_stage: str, messages: list[dict[str, Any]], *_a: Any, **_k: Any) -> dict[str, Any]:
        prompt = messages[0]["content"]
        prompts.append(prompt)
        return _named(prompt, lambda line: "Pat is away" in line)

    monkeypatch.setattr(private_reports, "stage_chat", chat_)
    return prompts


def _report(db: Any, source_id: str, text: str, level: int) -> str:
    title = f"Report {uuid4()}"
    findings = [{"text": "Orders ship.", "source_ids": [source_id]}]
    function_id = None
    if level == 1:
        active = "SELECT id::text FROM cmap.function WHERE active ORDER BY name LIMIT 1"
        if db.execute(active).fetchone() is None:
            db.commit()
            reseed()
        function_id = db.execute(active).fetchone()[0]
    row_id = function_id or str(uuid4())
    db.execute("DELETE FROM cmap.community WHERE id = %s", (row_id,))
    entity = str(uuid4())
    db.execute(
        "INSERT INTO cmap.community (id, level, title, report_md, findings, entity_ids, "
        "graph_version, content_hash, function_id, source_ids) "
        "VALUES (%s, %s, %s, %s, %s, %s::uuid[], 1, 'h', %s, %s::uuid[])",
        (row_id, level, title, text, json.dumps(findings), [entity], function_id, [source_id]),
    )
    db.execute(
        "INSERT INTO cmap.translation (kind, ref_id, field, lang, text) "
        "VALUES ('community', %s, 'report_md', 'zh-CN', 'translated')",
        (row_id,),
    )
    db.execute(
        "INSERT INTO cmap.open_question (question, why, entity_ids, state, source_ids) "
        "VALUES ('Who ships?', %s, %s::uuid[], 'open', %s::uuid[])",
        (title, [entity], [source_id]),
    )
    return row_id


def _current(db: Any, key: str) -> str:
    return db.execute(
        "SELECT source_id::text FROM cmap.intake_thread WHERE thread_key = %s", (key,)
    ).fetchone()[0]


def _stored_then_cut(db: Any, key: str, text: str, level: int) -> tuple[str, str, str]:
    """Store the chat whole, write a report on it, then store it again cut."""
    _since(db, "infinity")
    ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    old = _current(db, key)
    report = _report(db, old, text, level)
    _since(db, "-infinity")
    ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    db.commit()
    return report, old, _current(db, key)


def _shown(db: Any, report: str) -> tuple[Any, ...]:
    return db.execute(
        "SELECT report_md, source_ids::text[], rewrite_sources IS NOT NULL, "
        "(SELECT count(*) FROM cmap.translation WHERE ref_id = c.id AND text = 'translated') "
        "FROM cmap.community c WHERE id = %s",
        (report,),
    ).fetchone()


def _question_cites(db: Any) -> set[str]:
    rows = db.execute(
        "SELECT unnest(source_ids)::text FROM cmap.open_question WHERE question = 'Who ships?'"
    ).fetchall()
    return {r[0] for r in rows}


def _run(db: Any) -> None:
    job = db.execute(
        "SELECT id::text FROM cmap.job WHERE kind = 'check_held_reports' AND state = 'queued'"
    ).fetchone()[0]
    db.commit()
    private_reports.handle_check_held_reports({"id": job})
    db.commit()


def _waiting(db: Any) -> int:
    return db.execute("SELECT count(*) FROM cmap.held_report").fetchone()[0]


@pytest.mark.parametrize("level", [0, 1, 2])
def test_an_ordinary_report_waits_hidden_and_then_stays(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str], level: int  # noqa: F811
) -> None:
    key, _ = chat
    report, old, new = _stored_then_cut(db, key, ORDINARY, level)
    assert old != new
    held = _shown(db, report)
    assert held[0] != ORDINARY and held[3] == 0 and _waiting(db) == 1
    assert old in _question_cites(db)  # withdrawn, so hidden

    _run(db)
    # Its translation is not brought back: only the English text was asked about.
    assert _shown(db, report) == (ORDINARY, [new], True, 0)
    assert _question_cites(db) == {new} and _waiting(db) == 0
    assert len(judge) == 1 and PRIVATE in judge[0].split("\nREPORT LINES:\n")[0]
    # The removed line is kept nowhere by the check.
    jobs = db.execute("SELECT payload::text FROM cmap.job WHERE kind = 'check_held_reports'")
    assert PRIVATE not in str(jobs.fetchall())


@pytest.mark.parametrize("level", [0, 1, 2])
def test_a_retold_fact_blanks_the_report(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str], level: int  # noqa: F811
) -> None:
    key, _ = chat
    report, old, _new = _stored_then_cut(db, key, RETOLD, level)
    _run(db)
    held = _shown(db, report)
    assert held[0] != RETOLD and held[3] == 0 and _waiting(db) == 0
    assert old in _question_cites(db)


@pytest.mark.parametrize("answer", [
    "down", "not json", '{"found": false}', '{"found": [{"line": 99, "removed": 1}]}',
    '{"found": [{"line": 1}]}',
])
def test_a_failed_or_unsure_check_blanks(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], monkeypatch: pytest.MonkeyPatch, answer: str  # noqa: F811,E501
) -> None:
    def reply(*_a: Any, **_k: Any) -> dict[str, Any]:
        if answer == "down":
            raise PrivateTalkError("no answer")
        return {"choices": [{"message": {"content": answer}}]}

    monkeypatch.setattr(private_reports, "stage_chat", reply)
    key, _ = chat
    report, _old, _new = _stored_then_cut(db, key, ORDINARY, 0)
    _run(db)
    assert _shown(db, report)[0] is None and _waiting(db) == 0


def test_a_source_withdrawn_while_the_report_waits_keeps_it_blank(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str]  # noqa: F811
) -> None:
    key, _ = chat
    report, _old, new = _stored_then_cut(db, key, ORDINARY, 0)
    retract_or_delete_source_data(db, [new])
    db.commit()
    _run(db)
    assert _shown(db, report)[0] is None and _waiting(db) == 0


def test_a_source_withdrawn_for_another_reason_is_not_held(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]]  # noqa: F811
) -> None:
    key, _ = chat
    _since(db, "infinity")
    ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    report = _report(db, _current(db, key), ORDINARY, 0)
    retract_or_delete_source_data(db, [_current(db, key)])
    db.commit()
    assert _shown(db, report)[0] is None and _waiting(db) == 0


def _copy_of(db: Any, source_id: str) -> str:
    """The same source under another id."""
    copy = str(uuid4())
    db.execute(
        "INSERT INTO cmap.source SELECT (jsonb_populate_record(s, "
        "jsonb_build_object('id', %s::text, 'sha256', %s::text))).* "
        "FROM cmap.source s WHERE s.id = %s",
        (copy, uuid4().hex, source_id),
    )
    return copy


def test_a_conversation_cut_twice_is_followed_to_the_last_version(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str]  # noqa: F811
) -> None:
    key, _ = chat
    report, _old, middle = _stored_then_cut(db, key, ORDINARY, 0)
    last = _copy_of(db, middle)
    db.execute(
        "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin) "
        "VALUES (%s, %s, 'intake_update')",
        (last, middle),
    )
    db.execute(
        "UPDATE cmap.intake_thread SET source_id = %s WHERE thread_key = %s", (last, key)
    )
    retract_or_delete_source_data(db, [middle], cut_by={middle: last})
    db.commit()
    _run(db)
    assert _shown(db, report)[:2] == (ORDINARY, [last]) and _waiting(db) == 0


def _waits_on_a_replaced_copy(db: Any, key: str) -> tuple[str, str, str, str]:
    """A waiting report also rests on a copy that then gave way to another one (#520)."""
    report, _old, new = _stored_then_cut(db, key, ORDINARY, 0)
    copy, cover = _copy_of(db, new), _copy_of(db, new)
    db.execute("UPDATE cmap.source SET map_eligible = true WHERE id = %s", (cover,))
    db.execute(
        "UPDATE cmap.held_report SET source_ids = source_ids || %s::uuid, "
        "findings = findings || %s::jsonb",
        (copy, json.dumps([{"text": "It ships.", "source_ids": [copy]}])),
    )
    retract_or_delete_source_data(db, [copy], replaced_by={copy: cover})
    db.commit()
    return report, new, copy, cover


def test_a_waiting_report_follows_a_replaced_copy_and_comes_back(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str]  # noqa: F811
) -> None:
    key, _ = chat
    report, new, copy, cover = _waits_on_a_replaced_copy(db, key)
    _run(db)
    text, sources, rewrite, _ = _shown(db, report)
    assert text == ORDINARY and set(sources) == {new, cover} and rewrite
    findings = db.execute(
        "SELECT findings::text FROM cmap.community WHERE id = %s", (report,)
    ).fetchone()[0]
    assert cover in findings and copy not in findings
    # Erasing the old copy later still takes the report away.
    retract_or_delete_source_data(db, [copy], hard_delete=True)
    db.commit()
    assert _shown(db, report)[0] is None


def test_erasing_a_replaced_copy_removes_the_report_that_waits(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str]  # noqa: F811
) -> None:
    key, _ = chat
    report, _new, copy, _cover = _waits_on_a_replaced_copy(db, key)
    assert _waiting(db) == 1
    retract_or_delete_source_data(db, [copy], hard_delete=True)
    db.commit()
    assert _waiting(db) == 0 and _shown(db, report)[0] is None


def test_a_cut_version_replaced_by_a_copy_is_followed_too(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str]  # noqa: F811
) -> None:
    key, _ = chat
    report, _old, new = _stored_then_cut(db, key, ORDINARY, 0)
    cover = _copy_of(db, new)
    db.execute("UPDATE cmap.source SET map_eligible = true WHERE id = %s", (cover,))
    retract_or_delete_source_data(db, [new], replaced_by={new: cover})
    db.commit()
    _run(db)
    assert _shown(db, report)[:2] == (ORDINARY, [cover]) and _waiting(db) == 0
    # The private line was still asked about.
    assert len(judge) == 1 and PRIVATE in judge[0].split("\nREPORT LINES:\n")[0]


@pytest.mark.parametrize("text", [ORDINARY, f"{ORDINARY} {PRIVATE}"])
def test_a_file_closed_while_a_report_waits_stays_out_and_is_written_again(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str],  # noqa: F811
    text: str,
) -> None:
    key, _ = chat
    report, _old, new = _stored_then_cut(db, key, text, 0)
    other = _copy_of(db, new)
    db.execute(
        "UPDATE cmap.held_report SET source_ids = source_ids || %s::uuid", (other,)
    )
    db.execute("DELETE FROM cmap.job WHERE kind = 'project'")
    close_private_paper(db, other)
    db.commit()
    # Closing the file queues the rebuild itself: the check need not.
    queued = db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'project' AND state = 'queued'"
    ).fetchone()[0]
    assert queued == 1 and _waiting(db) == 1
    _run(db)
    # A clean answer about the other lines does not show text that used the file.
    assert _shown(db, report)[0] is None and _waiting(db) == 0
    held = db.execute(
        "SELECT count(*) FROM cmap.community WHERE report_md LIKE %s", (f"%{PRIVATE}%",)
    ).fetchone()[0]
    assert held == 0


def _cut_again(db: Any, key: str, old: str, report_text: str) -> None:
    """The cut again path for a version already stored: it is live and uncut once more."""
    db.execute("UPDATE cmap.source SET retracted_at = NULL WHERE id = %s", (old,))
    db.commit()
    assert ingest.ingest_thread(db, "teams_chat", key, "t", T0)[0] == "unchanged"
    db.commit()


def test_an_unchanged_cut_version_holds_reports_too_and_asks_again(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str]  # noqa: F811
) -> None:
    key, _ = chat
    report, old, new = _stored_then_cut(db, key, ORDINARY, 0)
    _run(db)
    assert _shown(db, report)[0] == ORDINARY and len(judge) == 1
    second = _report(db, old, RETOLD, 0)
    _cut_again(db, key, old, RETOLD)
    # The first report still marks the old version for rewriting, so it waits again too.
    assert _current(db, key) == new and _waiting(db) == 2
    _run(db)
    assert _shown(db, second)[0] is None and len(judge) > 1
    assert _shown(db, report)[0] == ORDINARY


@pytest.mark.parametrize("level,version", [(0, 1), (1, 2), (2, 1)])
def test_only_a_department_rejoins_a_newer_map(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str], level: int, version: int  # noqa: F811,E501
) -> None:
    key, _ = chat
    report, _old, _new = _stored_then_cut(db, key, ORDINARY, level)
    db.execute(
        "INSERT INTO cmap.community (level, title, report_md, entity_ids, graph_version) "
        "VALUES (0, 'newer', 'a newer build', '{}', 2)"
    )
    db.commit()
    _run(db)
    row = db.execute(
        "SELECT report_md, graph_version, cardinality(entity_ids) FROM cmap.community "
        "WHERE id = %s",
        (report,),
    ).fetchone()
    assert row == (ORDINARY, version, 1)


def test_the_same_words_from_another_speaker_do_not_keep_a_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said = {
        "old": ("t", [("Ann", "I am leaving."), ("Bo", "I am leaving.")]),
        "new": ("t", [("Bo", "I am leaving.")]),
    }
    monkeypatch.setattr(private_reports, "_said", lambda _conn, source_id: said[source_id])
    assert private_reports.removed_lines(None, ["old"], "new") == ["Ann: I am leaving."]


def test_a_line_repeated_word_for_word_needs_no_model(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str]  # noqa: F811
) -> None:
    key, _ = chat
    report, _old, _new = _stored_then_cut(db, key, f"{ORDINARY} {PRIVATE.upper()}", 0)
    _run(db)
    assert _shown(db, report)[0] is None and judge == []


def test_a_long_report_is_asked_in_pieces_and_one_is_enough(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str]  # noqa: F811
) -> None:
    key, _ = chat
    long = "\n".join([ORDINARY] * 300 + [RETOLD])
    report, _old, _new = _stored_then_cut(db, key, long, 0)
    _run(db)
    assert _shown(db, report)[0] is None
    assert len(judge) > 1 and max(len(q) for q in judge) < len(long)


def test_no_money_left_blanks(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key, _ = chat
    report, _old, _new = _stored_then_cut(db, key, ORDINARY, 0)
    monkeypatch.setattr(private_reports, "MONTHLY_USD", 0.0)
    _run(db)
    assert _shown(db, report)[0] is None and judge == [] and _waiting(db) == 0


def test_only_yes_or_no_is_kept(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str]  # noqa: F811
) -> None:
    key, _ = chat
    _stored_then_cut(db, key, ORDINARY, 0)
    _run(db)
    kept = "SELECT DISTINCT jsonb_object_keys(marks) FROM cmap.private_check WHERE rule = 'report'"
    assert db.execute(kept).fetchall() == [("found",)]


def test_a_text_written_while_the_model_answers_is_not_put_back(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key, _ = chat
    report, _old, _new = _stored_then_cut(db, key, ORDINARY, 0)

    def slow(*_a: Any, **_k: Any) -> dict[str, Any]:
        db.execute(
            "UPDATE cmap.held_report SET report_md = %s WHERE community_id = %s",
            (RETOLD, report),
        )
        db.commit()
        return {"choices": [{"message": {"content": '{"found": []}'}}]}

    monkeypatch.setattr(private_reports, "stage_chat", slow)
    _run(db)
    assert _shown(db, report)[0] is None and _waiting(db) == 1


def _closed_by_hand(db: Any, key: str, text: str) -> tuple[str, str]:
    """A report on a conversation that was then closed without its reports blanked."""
    _since(db, "infinity")
    ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    source = _current(db, key)
    report = _report(db, source, text, 0)
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted', map_eligible = false, "
        "quarantine_reason = 'private_paper' WHERE id = %s",
        (source,),
    )
    db.commit()
    return report, source


def _ask_closed_job(db: Any, write: bool) -> dict[str, Any]:
    with get_pool().connection() as conn:
        job = insert_job(conn, private_reports.KIND, {"closed": True, "write": write})
        conn.commit()
    private_reports.handle_check_held_reports(
        {"id": job, "payload": {"closed": True, "write": write}}
    )
    db.commit()
    return db.execute(
        "SELECT payload->'closed_found' FROM cmap.job WHERE id = %s", (job,)
    ).fetchone()[0]


def test_already_closed_sources_are_counted_before_anything_changes(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str]  # noqa: F811
) -> None:
    key, _ = chat
    report, _source = _closed_by_hand(db, key, ORDINARY)
    found = _ask_closed_job(db, write=False)
    assert found == {"reports": 1, "sources": 1, "conversations": 1, "pieces": 1}
    assert _shown(db, report)[0] == ORDINARY and _waiting(db) == 0 and judge == []


@pytest.mark.parametrize("text,kept", [(ORDINARY, True), (RETOLD, False)])
def test_a_report_on_a_closed_conversation_is_asked_about_its_private_lines(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str],  # noqa: F811
    text: str, kept: bool,
) -> None:
    key, _ = chat
    report, source = _closed_by_hand(db, key, text)
    _ask_closed_job(db, write=True)
    shown, cleared = db.execute(
        "SELECT report_md, cleared_ids::text[] FROM cmap.community WHERE id = %s", (report,)
    ).fetchone()
    assert PRIVATE in judge[0].split("\nREPORT LINES:\n")[0]
    once = len(judge)
    assert _waiting(db) == 0
    if not kept:
        assert shown is None
        return
    # It keeps the closed source in its list, and is not asked about it twice.
    assert (shown, cleared) == (text, [source]) and _shown(db, report)[1] == [source]
    # Marked, so the next build writes it again from what everyone may read.
    marked = db.execute(
        "SELECT rewrite_sources::text[] FROM cmap.community WHERE id = %s", (report,)
    ).fetchone()[0]
    assert marked == [source]
    assert _ask_closed_job(db, write=True)["reports"] == 0 and len(judge) == once


def test_a_line_named_with_a_closed_source_goes_without_a_second_question(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked_again = _confirming(monkeypatch, lambda: _told(False))
    key, _ = chat
    report, _source = _closed_by_hand(db, key, _laid_out(ORDINARY, "Pat is away."))
    _ask_closed_job(db, write=True)
    shown = _shown(db, report)[0]
    assert "Pat is away" not in shown and ORDINARY in shown
    assert asked_again == [] and _waiting(db) == 0


def _cards() -> list[str]:
    """The reports the map's department cards show."""
    found = map_api.get_function_cards(None)["functions"]
    return [card["report_id"] for card in found if card["report_id"]]


@pytest.mark.parametrize("text,kept", [(ORDINARY, True), (RETOLD, False)])
def test_a_held_or_blanked_report_never_reaches_a_card(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str],  # noqa: F811
    text: str, kept: bool,
) -> None:
    key, _ = chat
    report, _old, _new = _stored_then_cut(db, key, text, 1)
    assert _waiting(db) == 1 and _cards() == []
    _run(db)
    assert _cards() == ([report] if kept else [])


def test_a_report_on_a_closed_source_reaches_a_card_only_once_kept(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str]  # noqa: F811
) -> None:
    key, _ = chat
    _since(db, "infinity")
    ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    source = _current(db, key)
    report = _report(db, source, ORDINARY, 1)
    db.commit()
    assert _cards() == [report]
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted', map_eligible = false, "
        "quarantine_reason = 'private_paper' WHERE id = %s",
        (source,),
    )
    db.commit()
    assert _cards() == []  # closed, not asked about yet
    _ask_closed_job(db, write=True)
    assert _cards() == [report]


def _unanswered(db: Any) -> None:
    """Forget what other tests were answered about the same short lines."""
    db.execute("DELETE FROM cmap.private_check")


def _laid_out(summary: str, *findings: str, question: str = "Who ships?") -> str:
    """A report as one is stored: title, summary, findings, open questions."""
    lines = ["# T", "", summary, "", "## Findings", *(f"- {f}" for f in findings)]
    return "\n".join([*lines, "", "## Open questions", f"- {question}"])


def test_only_the_lines_that_say_it_are_left_out(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str],  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    key, _ = chat
    _unanswered(db)
    text = _laid_out(ORDINARY, "Orders ship.", RETOLD, question="Who ships?")
    report, _old, new = _stored_then_cut(db, key, text, 0)
    db.execute(
        "UPDATE cmap.held_report SET findings = %s WHERE community_id = %s",
        (json.dumps([{"text": "Orders ship."}, {"text": RETOLD}]), report),
    )
    db.commit()
    with caplog.at_level("INFO"):
        _run(db)
    shown = _shown(db, report)
    assert shown[:3] == (text.replace(f"- {RETOLD}\n", ""), [new], True)
    kept = db.execute("SELECT findings FROM cmap.community WHERE id = %s", (report,)).fetchone()
    assert kept[0] == [{"text": "Orders ship."}]
    assert _question_cites(db) == {new}
    assert RETOLD not in caplog.text and PRIVATE not in caplog.text


def test_a_question_that_says_it_stays_hidden_and_is_dismissed(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str]  # noqa: F811
) -> None:
    key, _ = chat
    _unanswered(db)
    report, old, _new = _stored_then_cut(db, key, _laid_out(ORDINARY, "Orders ship."), 0)
    db.execute("UPDATE cmap.open_question SET question = %s WHERE question = 'Who ships?'", (RETOLD,))
    db.execute(
        "UPDATE cmap.held_report SET report_md = %s WHERE community_id = %s",
        (_laid_out(ORDINARY, "Orders ship.", question=RETOLD + "  "), report),
    )
    db.commit()
    _run(db)
    assert RETOLD not in _shown(db, report)[0]
    row = db.execute(
        "SELECT state, source_ids::text[] FROM cmap.open_question WHERE question = %s", (RETOLD,)
    ).fetchone()
    assert row[0] == "dismissed" and old in row[1]


def test_two_lines_that_only_together_say_it_are_both_left_out(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def both(_stage: str, messages: list[dict[str, Any]], *_a: Any, **_k: Any) -> dict[str, Any]:
        prompt = messages[0]["content"]
        together = "Pat is out" in prompt and "for weeks" in prompt
        return _named(prompt, lambda line: together and ("Pat is out" in line or "weeks" in line))

    monkeypatch.setattr(private_reports, "stage_chat", both)
    key, _ = chat
    _unanswered(db)
    text = _laid_out(ORDINARY, "Pat is out.", "The cover runs for weeks.")
    report, _old, _new = _stored_then_cut(db, key, text, 0)
    _run(db)
    shown = _shown(db, report)[0]
    assert "Pat is out" not in shown and "for weeks" not in shown and ORDINARY in shown


def test_a_summary_that_says_it_blanks_the_report(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], judge: list[str]  # noqa: F811
) -> None:
    key, _ = chat
    report, _old, _new = _stored_then_cut(db, key, _laid_out(RETOLD, "Orders ship."), 0)
    _run(db)
    assert _shown(db, report)[0] is None


# The shapes of the sentences live cuts: a person out with what waits on it, a team's
# yearly leave, and the plain question beside them. Every name and word is made up.
SHAPES = [
    "Ana: @Mira Holt @Sana Iqbal - Dev is out until Monday so we will not get notes until he is back.",
    "Ana: QBX team is OOO for their annual leave and should be back on 3-14.",
    "Ana: But Can I send what we have to him?",
]
SHOWN = ["Notes wait because Dev is away until next week.", "Licensor notes are still awaited."]


def _reply(monkeypatch: pytest.MonkeyPatch, **one: Any) -> list[tuple[int, int]] | None:
    content = json.dumps({"found": [{"line": 1, "removed": 1} | one]})
    body = {"choices": [{"message": {"content": content}}]}
    monkeypatch.setattr(private_reports, "stage_chat", lambda *_a, **_k: body)
    return private_reports.names(get_settings(), SHOWN, SHAPES)[0]


@pytest.mark.parametrize(
    ("private", "repeats"),
    [
        ("Dev is out until Monday", "Dev is away until next week"),
        ("dev is out  until monday.", "“Dev is away until next week”"),
    ],
)
def test_a_line_is_named_with_both_quotes_really_there(
    monkeypatch: pytest.MonkeyPatch, private: str, repeats: str
) -> None:
    assert _reply(monkeypatch, private=private, repeats=repeats) == [(0, 0)]


@pytest.mark.parametrize(
    ("private", "repeats"),
    [
        (None, "Dev is away until next week"),
        ("Dev is out until Monday", None),
        ("", "Dev is away until next week"),
        ("Dev is out until Monday", "."),
        ("Dev is on leave", "Dev is away until next week"),  # invented
        ("Dev is out until Monday", "Dev is on holiday"),  # invented
        ("back on 3-14", "Dev is away until next week"),  # from another removed line
        ("Dev is out until Monday", "Licensor notes are still awaited"),  # another report line
        (["Dev is out"], "Dev is away until next week"),
    ],
)
def test_a_line_stays_when_a_quote_is_missing_or_not_in_its_text(
    monkeypatch: pytest.MonkeyPatch, private: Any, repeats: Any
) -> None:
    quotes = {k: v for k, v in {"private": private, "repeats": repeats}.items() if v is not None}
    assert _reply(monkeypatch, **quotes) == []


def test_marks_of_emphasis_do_not_spoil_a_quote() -> None:
    assert private_reports._quoted("Dev’s leave", "- **Dev's** leave")
    assert not private_reports._quoted("**", "anything")


def test_a_report_named_without_quotes_comes_back_whole(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    def chat_(_stage: str, messages: list[dict[str, Any]], *_a: Any, **_k: Any) -> dict[str, Any]:
        return _named(messages[0]["content"], lambda _line: True, repeats="not in the report")

    monkeypatch.setattr(private_reports, "stage_chat", chat_)
    key, _ = chat
    report, _old, _new = _stored_then_cut(db, key, ORDINARY, 0)
    _run(db)
    assert _shown(db, report)[0] == ORDINARY
    assert _waiting(db) == 0


def test_an_answer_saved_in_the_old_shape_is_asked_again_and_does_not_blank(
    db: Any, judge: list[str]
) -> None:
    """Before deleted mail, the saved answer was the report line numbers alone."""
    lines, body = [f"Kim: {PRIVATE} {uuid4()}"], [f"- {ORDINARY}"]
    parts = [
        private_reports.PROMPT_PATH.read_text(encoding="utf-8"),
        private_reports._numbered(lines),
        private_reports._numbered(body),
    ]
    db.execute(
        "INSERT INTO cmap.private_check (question_sha256, rule, marks, usd, stored) "
        "VALUES (%s, 'report', '{\"found\": [0]}', 0, false)",
        (hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest(),),
    )
    db.commit()
    assert private_reports._judged(get_settings(), [], body, lines, False) == []
    assert len(judge) == 1


def _confirming(monkeypatch: pytest.MonkeyPatch, answer: Callable[[], dict[str, Any]]) -> list[str]:
    """A model that names every line that says Pat, then answers as told."""
    asked_again: list[str] = []

    def chat_(_stage: str, messages: list[dict[str, Any]], *_a: Any, **_k: Any) -> dict[str, Any]:
        prompt = messages[0]["content"]
        if "\nREMOVED SENTENCE:\n" not in prompt:
            return _named(prompt, lambda line: "Pat is away" in line)
        asked_again.append(prompt)
        return answer()

    monkeypatch.setattr(private_reports, "stage_chat", chat_)
    return asked_again


def _fail() -> dict[str, Any]:
    raise RuntimeError("no reply")


@pytest.mark.parametrize(
    ("answer", "goes"),
    [
        (lambda: _told(False), False),
        (lambda: _told(True), True),
        (lambda: _told("no"), True),  # not a yes or no
        (lambda: {"choices": [{"message": {"content": "not json"}}]}, True),
        (_fail, True),
    ],
)
def test_a_named_line_stays_only_on_a_clear_no(
    db: Any, monkeypatch: pytest.MonkeyPatch, answer: Callable[[], dict[str, Any]], goes: bool
) -> None:
    asked_again = _confirming(monkeypatch, answer)
    lines = [f"Kim: {PRIVATE} {uuid4()}"]
    body = [f"- {ORDINARY} {uuid4()}", f"- {RETOLD} {uuid4()}"]
    gone = private_reports._judged(get_settings(), [], body, lines, False)
    assert gone == ([body[1]] if goes else [])
    # One question, about the named line and the removed line it was named with.
    assert len(asked_again) == 1
    assert lines[0] in asked_again[0] and body[1] in asked_again[0]
    assert body[0] not in asked_again[0]


def test_a_wrongly_named_summary_no_longer_blanks(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _confirming(monkeypatch, lambda: _told(False))
    lines = [f"Kim: {PRIVATE} {uuid4()}"]
    gone = private_reports._judged(get_settings(), [f"{RETOLD} {uuid4()}"], [ORDINARY], lines, False)
    assert gone == []


@pytest.mark.parametrize(
    ("was", "removed"),
    [("Re: Lunch", []), ("RE: RE: Lunch", []), ("re : Lunch", []), ("Fw: Lunch", ["Subject: Fw: Lunch"])],
)
def test_a_subject_that_differs_only_in_reply_marks_is_not_a_removed_line(
    monkeypatch: pytest.MonkeyPatch, was: str, removed: list[str]
) -> None:
    said = {"old": (was, [("Ann", "Hello.")]), "new": ("RE: Lunch", [("Ann", "Hello.")])}
    monkeypatch.setattr(private_reports, "_said", lambda _conn, source_id: said[source_id])
    assert private_reports.removed_lines(None, ["old"], "new") == removed


SIGNATURE = "Ann: Senior Merchandiser"
SHORT_FACT = "Ann: Pat fired"


@pytest.fixture()
def repeats(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    """``_judged`` with a silent first question; the confirming ones it was asked."""
    asked_about: list[tuple[str, str, str]] = []

    def confirmed(_cfg: Any, removed: str, line: str, _stored: bool, path: Any, *_: Any) -> bool:
        asked_about.append((removed, line, path.name))
        return "fired" in removed or "lymphoma" in removed

    monkeypatch.setattr(private_reports, "_asked", lambda *_a, **_k: [])
    monkeypatch.setattr(private_reports, "_confirmed", confirmed)
    return asked_about


def _gone(body: list[str], lines: list[str], **kw: Any) -> list[str] | None:
    return private_reports._judged(None, ["Sampling"], body, lines, False, **kw)


@pytest.mark.parametrize(
    "removed,line,goes",
    [
        (SIGNATURE, "Alice (Senior Merchandiser) sends artwork.", False),
        (SHORT_FACT, "Pat fired; Ling follows up.", True),
        # Three words, but too short for the word-for-word rule to see.
        ("Ann: is on leave", "Pat is on leave until May.", False),
    ],
)
def test_a_short_repeat_is_confirmed_before_it_is_cut(
    repeats: list[tuple[str, str, str]], removed: str, line: str, goes: bool
) -> None:
    assert _gone([ORDINARY, line], [removed]) == ([line] if goes else [])
    assert repeats == [(removed, line, "confirm_repeat.md")]


def test_a_short_repeat_names_whole_words_only(repeats: list[tuple[str, str, str]]) -> None:
    assert _gone(["The kiln was misfired."], [SHORT_FACT, "Ann: fired"]) == []
    assert repeats == []


def test_a_longer_repeat_and_a_closed_source_need_no_question(
    repeats: list[tuple[str, str, str]],
) -> None:
    line = "Alice (Senior Merchandiser) sends artwork."
    assert _gone([line], ["Ann: Alice (Senior Merchandiser) sends"]) == [line]
    assert _gone([line], [SIGNATURE], whole=frozenset({SIGNATURE})) == [line]
    assert repeats == []


@pytest.mark.parametrize("fact,blank", [("Ann: lymphoma results", True), ("Ann: offer sheet", False)])
def test_a_short_repeat_over_two_lines_is_asked_about(
    repeats: list[tuple[str, str, str]], fact: str, blank: bool
) -> None:
    first, second = fact.split(": ")[1].split()
    body = [f"Waiting on {first}", f"{second} for the file."]
    assert _gone(body, [fact]) == (None if blank else [])
    assert [name for _, _, name in repeats] == ["confirm_repeat.md"]


def test_a_line_cleared_on_its_own_is_asked_again_where_it_stands(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = iter([False, True])
    asked_again = _confirming(monkeypatch, lambda: _told(next(answers)))
    line = f"- {RETOLD} {uuid4()}"
    md = f"# T\n\nWeek.\n\n## Employees facing termination\n{line}\n- {ORDINARY}"
    gone = private_reports._judged(
        get_settings(), [], [line], [f"Kim: {PRIVATE} {uuid4()}"], False, report_md=md
    )
    assert gone == [line]
    alone, placed = asked_again
    assert "Employees facing termination" not in alone
    assert "## Employees facing termination" in placed and ORDINARY in placed


def test_around_is_the_heading_and_the_line_on_each_side() -> None:
    md = "# T\n\n## Staff leaving\n\n- one\n- two\n- three\n- four\n## Next\n- five"
    assert private_reports._around(md, "- three", "- three") == "## Staff leaving\n- two\n- four"
    assert private_reports._around(md, "- one", "- two") == "## Staff leaving\n- three"
    assert private_reports._around(md, "- four", "- four") == "## Staff leaving\n- three"
    assert private_reports._around(md, "- gone", "- gone") == ""


def test_money_running_out_at_the_second_question_blanks_rather_than_cuts(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    left = iter([True, False])
    monkeypatch.setattr(private_reports, "_money_left", lambda *_: next(left))
    _confirming(monkeypatch, lambda: _told(True))
    body = [f"- {RETOLD} {uuid4()}"]
    with pytest.raises(private_reports.PrivateTalkError):
        private_reports._judged(get_settings(), [], body, [f"Kim: {PRIVATE} {uuid4()}"], False)


def test_a_long_line_is_not_asked_about_again(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked_again = _confirming(monkeypatch, lambda: _told(False))
    line = f"- {RETOLD} " + "carton " * private_reports.PLACE_WORDS + str(uuid4())
    md = f"## Employees facing termination\n{line}"
    gone = private_reports._judged(
        get_settings(), [], [line], [f"Kim: {PRIVATE} {uuid4()}"], False, report_md=md
    )
    assert gone == [] and len(asked_again) == 1


def test_a_deleted_answer_is_read_with_its_question(monkeypatch: pytest.MonkeyPatch) -> None:
    """The second look at a deleted-mail line sees what stands around it (#2986)."""
    lines = ["- Which sample did the buyer refuse?", "- The blue one.", "- Order 4471 ships Friday."]
    only = "The buyer refused the blue sample."
    placed: list[str] = []

    def model(_cfg: Any, prompt: str) -> tuple[dict[str, Any], float]:
        if "\nREPORT LINES:\n<<<" in prompt:
            reply: dict[str, Any] = {
                "found": [{"line": 2, "removed": 1, "deleted": only, "repeats": "The blue one"}]
            }
        elif "\nREMAINING LINES:\n<<<" in prompt:
            reply = {"said": False}
        else:
            if "\nAROUND IT:\n<<<" in prompt:
                placed.append(prompt.split("\nAROUND IT:\n<<<\n")[1])
            reply = {"tells": "\nAROUND IT:\n<<<" in prompt}
        return {"choices": [{"message": {"content": json.dumps(reply)}}]}, 0.0

    monkeypatch.setattr(private_reports, "_model", model)
    monkeypatch.setattr(private_reports, "_cached", lambda parts, stored, ask: ask()[0])
    md = "\n".join(lines)
    gone = private_reports._rests_on_deleted(
        get_settings(), lines, [only], {"": [lines[2]]}, False, md
    )
    assert gone == {1}
    assert lines[0] in placed[0] and lines[2] in placed[0]


def test_money_running_out_after_a_clear_no_blanks_too(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    left = iter([True, True, False])  # the first question, the line alone, then none
    monkeypatch.setattr(private_reports, "_money_left", lambda *_: next(left))
    asked_again = _confirming(monkeypatch, lambda: _told(False))
    line = f"- {RETOLD} {uuid4()}"
    md = f"## Employees facing termination\n{line}"
    with pytest.raises(private_reports.PrivateTalkError):
        private_reports._judged(
            get_settings(), [], [line], [f"Kim: {PRIVATE} {uuid4()}"], False, report_md=md
        )
    assert len(asked_again) == 1


def test_a_line_standing_twice_shows_both_places() -> None:
    md = (
        "# T\n\n## Sample room contacts\n- Jordan Taylor\n- Casey Ng\n\n"
        "## Employees facing termination\n- Jordan Taylor"
    )
    around = private_reports._around(md, "- Jordan Taylor", "- Jordan Taylor")
    assert "## Sample room contacts" in around
    assert "## Employees facing termination" in around


def test_words_before_a_colon_count_toward_a_long_line(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked_again = _confirming(monkeypatch, lambda: _told(False))
    long = "carton " * private_reports.PLACE_WORDS
    line = f"- {long}: {RETOLD} {uuid4()}"
    gone = private_reports._judged(
        get_settings(), [], [line], [f"Kim: {PRIVATE} {uuid4()}"], False,
        report_md=f"## Employees facing termination\n{line}",
    )
    assert gone == [] and len(asked_again) == 1


def test_a_short_line_is_shown_to_the_first_question_with_its_heading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    shown: list[list[str]] = []

    def first(_cfg: Any, report: list[str], *_: Any, **_k: Any) -> list[tuple[int, int]]:
        shown.append(report)
        return []

    monkeypatch.setattr(private_reports, "_asked", first)
    long = "- " + "carton " * private_reports.HEADED_WORDS
    md = f"## Employees facing termination\n- Jordan Taylor\n{long}"
    private_reports._judged(
        get_settings(), [], ["- Jordan Taylor", long], ["Kim: something else entirely"], False,
        ["Kim: another thing altogether"], report_md=md,
    )
    headed = ["Employees facing termination: - Jordan Taylor", long]
    assert shown == [headed, headed]  # the private-line question, then the deleted-mail one


def test_words_running_over_two_lines_are_asked_about_though_one_line_holds_them_too(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[str] = []
    monkeypatch.setattr(private_reports, "_asked", lambda *_a, **_k: [])
    monkeypatch.setattr(
        private_reports, "_confirmed", lambda _cfg, _removed, line, *_: seen.append(line)
    )
    body = ["The teal lamp ships soon and the teal", "lamp was the one."]
    private_reports._judged(get_settings(), [], body, ["Kim: teal lamp"], False)
    assert "\n".join(body) in seen


def test_a_private_cut_stays_one_when_the_rest_is_deleted(
    db: Any,
    asked: list[str],  # noqa: F811
    chat: tuple[str, list[bytes]],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def chat_(_stage: str, messages: list[dict[str, Any]], *_a: Any, **_k: Any) -> dict[str, Any]:
        prompt = messages[0]["content"]
        if "\nREMOVED LINES:\n" in prompt or "\nREMOVED SENTENCE:\n" in prompt:
            return _named(prompt, lambda line: "Pat is away" in line)
        # The deleted-mail questions find nothing: another source says it all.
        return {"choices": [{"message": {"content": json.dumps({"found": []})}}]}

    monkeypatch.setattr(private_reports, "stage_chat", chat_)
    key, _ = chat
    text = f"# T\n\nWeek.\n\n## Findings\n- {ORDINARY}\n- {RETOLD}"
    report, _old, new = _stored_then_cut(db, key, text, 0)
    other = _other_source(db, RETOLD)
    db.execute(
        "UPDATE cmap.held_report SET source_ids = source_ids || %s::uuid WHERE community_id = %s",
        (other, report),
    )

    private_reports.hold_removed(db, [new])
    for (item,) in db.execute(
        "SELECT external_id FROM cmap.intake_item WHERE origin = 'teams_chat' "
        "AND thread_key = %s",
        (key,),
    ).fetchall():
        retract_intake_item(db, "teams_chat", item)
    private_reports.queue_check(db, [new])
    db.commit()
    _run(db)

    text = str(_shown(db, report)[0])
    assert ORDINARY in text and RETOLD not in text


def _held_for_a_version(db: Any, visibility: str = "quarantined") -> tuple[str, str, str]:
    """A report blanked and held 31 minutes ago for a conversation's new version."""
    name = str(uuid4())
    source = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, read_state, "
        "origin, external_ref, visibility_scope) VALUES "
        "('transcript', %s, %s, %s, 10, 'read', 'email', %s, %s) RETURNING id::text",
        (name, f"cmap/test/{name}", f"sha-{name}", name, visibility),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.intake_item (origin, thread_key, external_id, sent_at) "
        "VALUES ('email', %s, %s, now())",
        (name, name),
    )
    report = db.execute(
        "INSERT INTO cmap.community (level, entity_ids, graph_version, source_ids) "
        "VALUES (0, '{}', 1, %s::uuid[]) RETURNING id::text",
        ([source],),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.held_report (community_id, report_md, findings, incomplete, entity_ids, "
        "source_ids, closed, replaced, stored, removed, held_at) VALUES (%s, 'x', '[]', false, '{}', "
        "%s::uuid[], '{}', jsonb_build_object(%s::text, %s::text), false, %s::uuid[], "
        "now() - interval '31 minutes')",
        (report, [source], source, source, [source]),
    )
    return report, source, name


def _repair_takes(db: Any) -> list[str]:
    from brain.graph.communities import blank_reports

    return blank_reports(db)


def test_a_report_waiting_for_a_version_that_is_not_coming_goes_to_the_repair(
    db: Any,
) -> None:
    report, _source, _name = _held_for_a_version(db)
    assert _repair_takes(db) == [report]


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE cmap.held_report SET held_at = now() - interval '29 minutes'",
        # A new version is on its way: its conversation is queued to be read.
        "INSERT INTO cmap.job (kind, payload) SELECT 'intake_ingest', "
        "jsonb_build_object('origin', 'email', 'thread_prefix', external_ref) "
        "FROM cmap.source",
        "INSERT INTO cmap.intake_thread (origin, thread_key) "
        "SELECT 'email', external_ref FROM cmap.source",
        "UPDATE cmap.source SET visibility_scope = 'workspace'",
        # Its conversation has no message left: the check asks about it.
        "UPDATE cmap.intake_item SET retracted_at = now()",
    ],
)
def test_a_report_that_can_still_come_back_is_left_to_the_check(
    db: Any, change: str
) -> None:
    _held_for_a_version(db)
    db.execute(change)
    assert _repair_takes(db) == []


def test_a_later_closing_gets_a_repair_of_its_own(db: Any) -> None:
    from brain.graph.communities import repair_allowed

    db.execute(
        "INSERT INTO cmap.job (kind, payload, state, created_at, finished_at) VALUES "
        "('communities', '{\"repair\": true}', 'done', now() - interval '20 minutes', now())"
    )
    assert not repair_allowed(db)
    _held_for_a_version(db)  # left to the repair only since that run
    assert repair_allowed(db)
    db.execute("UPDATE cmap.job SET created_at = now()")
    assert not repair_allowed(db)
