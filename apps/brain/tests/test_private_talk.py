"""Private talk never reaches Oracle; the business around it does. Every line here is invented."""

from __future__ import annotations

import json
import re
from typing import Any
from uuid import uuid4

import pytest

from brain.extract.decisions import _load_source, extract_source
from brain.extract.flat import handle_classify_extract
from brain.intake import ingest, private_talk
from brain.intake.private_papers import closed_as_private
from brain.intake.private_talk import PrivateTalkError, drop_private, questions
from tests.test_intake_screen import T0

PRIVATE = "Pat is out for knee surgery."
PAPER = "Here is my tax return."
LINK = "https://example.test/sign/123"
ALL_PRIVATE = "Kim's raise"  # a conversation with these words is about nothing else
WHOLE = '{"answer": "whole"}'


@pytest.fixture()
def asked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A model that knows the invented private lines; the questions it was sent."""
    prompts: list[str] = []

    def chat(_stage: str, messages: list[dict[str, Any]], *_a: Any, **_k: Any) -> dict[str, Any]:
        prompt = messages[0]["content"]
        if WHOLE in prompt:  # the question about the whole conversation
            said = WHOLE if ALL_PRIVATE in prompt else '{"answer": "lines"}'
            return {"choices": [{"message": {"content": said}}], "usage": {"cost": 0.0001}}
        prompts.append(prompt)
        found = [
            {"first": int(n), "last": int(n), "kind": kind}
            for n, line in re.findall(r"^\[(\d+)\] (.*)$", prompt.split("<<<\n")[1], re.M)
            for text, kind in ((PRIVATE, "health"), (PAPER, "tax"))
            if text in line
        ]
        content = json.dumps({"private": found})
        return {"choices": [{"message": {"content": content}}], "usage": {"cost": 0.001}}

    monkeypatch.setattr(private_talk, "stage_model", lambda *_a: "test-model")
    monkeypatch.setattr(private_talk, "stage_chat", chat)
    return prompts


def _turns(*texts: str) -> list[dict[str, Any]]:
    return [{"speaker": "Kim", "text": text, "timestamp": T0.isoformat()} for text in texts]


def _texts(conn: Any, *texts: str) -> list[str]:
    result = drop_private(conn, _turns(*texts), "email")
    assert result is not None
    return [turn["text"] for turn in result.turns]


def test_only_the_private_line_goes(db: Any, asked: list[str]) -> None:
    mail = f"Hi all,\n{PRIVATE} PO 4471 ships Friday.\n\nThanks"
    untouched = "Two  spaces\n\nand a blank line"
    assert _texts(db, mail, untouched) == ["Hi all,\nPO 4471 ships Friday.\nThanks", untouched]
    db.rollback()


def test_a_message_left_empty_goes_and_a_wholly_private_one_gives_nothing(
    db: Any, asked: list[str]
) -> None:
    assert _texts(db, PRIVATE, "Ship it") == ["Ship it"]
    note = "[1 attached file(s) read separately]"
    assert _texts(db, PRIVATE, f"{PRIVATE}\n{note}") == []
    db.rollback()


@pytest.mark.parametrize(
    ("origin", "said", "left"),
    [
        ("email", "whole", 0),
        ("teams_chat", "unsure", 0),
        ("teams_chat", "no answer", 0),
        ("email", "lines", 1),
        ("clickup", "whole", 1),
    ],
)
def test_a_conversation_about_a_private_matter_is_left_out_whole(
    db: Any,
    asked: list[str],
    monkeypatch: pytest.MonkeyPatch,
    origin: str,
    said: str,
    left: int,
) -> None:
    line_check = private_talk.stage_chat
    calls: list[str] = []

    def chat(stage: str, messages: list[dict[str, Any]], *a: Any, **k: Any) -> dict[str, Any]:
        if WHOLE not in messages[0]["content"]:
            return line_check(stage, messages, *a, **k)
        calls.append(messages[0]["content"])
        return {"choices": [{"message": {"content": json.dumps({"answer": said})}}]}

    monkeypatch.setattr(private_talk, "stage_chat", chat)
    turns = private_talk.with_title(_turns(PRIVATE, f"See you {uuid4()}"), "Next week")
    result = drop_private(db, turns, origin)
    assert result is not None and result.lines == 1
    assert len(private_talk.split_title(result.turns)[1]) == left
    if origin == "clickup":
        assert calls == []
    else:
        assert f"Subject: Next week\nNext week\n[private] {PRIVATE}\nSee you" in calls[0]
        asks = 2 if said == "no answer" else 1  # an unusable reply is tried twice, not kept
        assert len(calls) == asks
        assert drop_private(db, turns, origin) == result
        assert len(calls) == (4 if said == "no answer" else 1)
    db.rollback()


def test_a_conversation_without_a_private_line_is_not_asked_about(
    db: Any, asked: list[str]
) -> None:
    said = f"{ALL_PRIVATE} is a design name {uuid4()}"
    assert _texts(db, said) == [said]
    db.rollback()


def test_numbers_the_model_missed_go_too(db: Any, asked: list[str]) -> None:
    iban = "GB82 WEST 1234 5698 7654 32"  # the example from the standard
    form = f"Account Number:\n12345678\n{iban}\nRouting: 021000021\nPO 12345678"
    # A supplier's bank details stay; beside a person's paper they are taken for private.
    assert _texts(db, form) == [form]
    assert _texts(db, PAPER, form) == ["Account Number:\nPO 12345678"]
    social = "Her number is 219-09-9999"
    assert _texts(db, f"PO 4471\n{social}\nTel 212-555-0123") == ["PO 4471\nTel 212-555-0123"]
    db.rollback()


def test_the_link_to_a_private_paper_goes_too(db: Any, asked: list[str]) -> None:
    assert _texts(db, f"{PAPER}\nSign at {LINK}\nBye", f"Artwork: {LINK}") == [
        "Bye",
        f"Artwork: {LINK}",
    ]
    db.rollback()


def test_an_answer_is_kept_and_never_asked_twice(db: Any, asked: list[str]) -> None:
    turns = _turns(*[f"Line {n} about PO {uuid4()}" for n in range(50)], PRIVATE)
    first = drop_private(db, turns, "teams_chat")
    assert len(asked) == 2 and first is not None and first.lines == 1
    assert drop_private(db, turns, "teams_chat") == first
    assert len(asked) == 2
    kept = db.execute(
        "SELECT marks FROM cmap.private_check WHERE question_sha256 = ANY(%s)",
        ([q.sha for q in questions(turns, "teams_chat")],),
    ).fetchall()
    assert sorted(kept, key=str) == [({"50": "health"},), ({},)]  # no text
    db.rollback()


def test_no_answer_stops_and_an_unusable_one_loses_the_stretch(
    db: Any, asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise PrivateTalkError("no route")

    text = f"PO {uuid4()}"
    monkeypatch.setattr(private_talk, "stage_chat", down)
    with pytest.raises(PrivateTalkError):
        drop_private(db, _turns(text), "email")
    monkeypatch.setattr(
        private_talk, "stage_chat", lambda *_a, **_k: {"choices": [{"message": {"content": "no"}}]}
    )
    assert _texts(db, text) == []
    sha = questions(_turns(text), "email")[0].sha
    count = "SELECT count(*) FROM cmap.private_check WHERE question_sha256 = %s"
    assert db.execute(count, (sha,)).fetchone()[0] == 0  # asked again next time
    db.rollback()


def test_the_month_has_a_limit(
    db: Any, asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(private_talk, "MONTHLY_USD", 0.0)
    assert drop_private(db, _turns(f"PO {uuid4()}"), "email") is None
    assert asked == []
    db.rollback()


def test_line_numbers_that_cannot_be_right_are_no_answer() -> None:
    question = private_talk.Question("s", "p", 40, 79)
    for first, last in ((60, 50), (5, 9), (100, 120)):
        reply = json.dumps({"private": [{"first": first, "last": last}]})
        with pytest.raises(private_talk.UnusableReplyError):
            private_talk._marks(reply, question)
    # A context line is judged by the neighbouring question.
    reply = json.dumps({"private": [{"first": 38, "last": 40, "kind": "pay"}]})
    assert private_talk._marks(reply, question) == {40: "pay"}


def test_without_a_model_nothing_passes(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(private_talk, "stage_model", lambda *_a: None)
    with pytest.raises(PrivateTalkError):
        drop_private(db, _turns("PO 4471"), "email")
    db.rollback()


@pytest.fixture()
def chat(db: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[str, list[bytes]]:
    key = f"synthetic-{uuid4()}"
    saved: list[bytes] = []
    files: dict[str, bytes] = {}

    class Store:
        def upload(self, path: str, data: bytes, _type: str) -> None:
            saved.append(data)
            files[path] = data

        def download(self, path: str) -> bytes:
            return files[path]

    monkeypatch.setattr(ingest.storage_mod, "get_storage", Store)
    db.execute(
        "INSERT INTO cmap.worker_setting (id) VALUES (true) ON CONFLICT DO NOTHING"
    )
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, title, verdict) "
        "VALUES ('teams_chat', %s, 't', 'kept')",
        (key,),
    )
    for n, text in enumerate((f"PO {key} ships Friday", PRIVATE)):
        db.execute(
            "INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at, body_text, "
            "raw, content_hash) VALUES ('teams_chat', %s, %s, %s, %s, '{}', 'h')",
            (f"{key}-{n}", key, T0, text),
        )
    return key, saved


def _since(db: Any, when: str) -> None:
    db.execute("UPDATE cmap.worker_setting SET private_talk_since = %s WHERE id", (when,))


@pytest.mark.parametrize("withdrawn", [False, True])
def test_a_message_given_back_is_checked_however_old_it_is(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], withdrawn: bool
) -> None:
    """The evidence is what ``held_copies._release`` writes for each of its two groups."""
    key, saved = chat
    evidence: dict[str, Any] = {"held_copy_released": "2026-12-25"}
    if withdrawn:
        evidence |= {"restored_retractions": ["2026-12-13T00:00:00+00:00"], "prior_reason": None}
    db.execute(
        "UPDATE cmap.intake_item SET collected_at = '2000-01-01', "
        "withdrawal_evidence = %s::jsonb WHERE thread_key = %s",
        (json.dumps(evidence), key),
    )
    _since(db, "now")
    assert ingest.ingest_thread(db, "teams_chat", key, "t", T0)[0] == "created"
    assert PRIVATE.encode() not in saved[0] and b"ships Friday" in saved[0]


def test_a_stored_chat_gets_a_clean_version_and_the_old_one_is_withdrawn(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]]
) -> None:
    key, saved = chat
    _since(db, "infinity")
    assert ingest.ingest_thread(db, "teams_chat", key, "t", T0)[0] == "created"
    assert PRIVATE.encode() in saved[0] and asked == []  # stored ones wait for their turn

    _since(db, "-infinity")
    assert ingest.ingest_thread(db, "teams_chat", key, "t", T0)[0] == "versioned"
    assert PRIVATE.encode() not in saved[1] and b"ships Friday" in saved[1]
    sources = db.execute(
        "SELECT s.retracted_at IS NOT NULL, s.id = t.source_id FROM cmap.source s "
        "JOIN cmap.intake_thread t ON t.thread_key = s.external_ref "
        "WHERE s.external_ref = %s",
        (key,),
    ).fetchall()
    assert sorted(sources) == [(False, True), (True, False)]
    # The message itself stays, so the cut can be undone.
    stored = "SELECT count(*) FROM cmap.intake_item WHERE thread_key = %s AND body_text = %s"
    assert db.execute(stored, (key, PRIVATE)).fetchone()[0] == 1

    assert ingest.ingest_thread(db, "teams_chat", key, "t", T0)[0] == "unchanged"
    assert len(asked) == 1 and len(saved) == 2

    # The next message replaces the clean version in the usual way, without withdrawing it.
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at, body_text, raw, "
        "content_hash) VALUES ('teams_chat', %s, %s, %s, 'It shipped', '{}', 'h')",
        (f"{key}-2", key, T0),
    )
    assert ingest.ingest_thread(db, "teams_chat", key, "t", T0)[0] == "versioned"
    live = "SELECT count(*) FROM cmap.source WHERE external_ref = %s AND retracted_at IS NULL"
    assert db.execute(live, (key,)).fetchone()[0] == 2
    db.rollback()


def test_a_private_subject_goes_and_a_business_one_stays(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]]
) -> None:
    key, _ = chat
    _since(db, "-infinity")
    titles = "SELECT title FROM cmap.source WHERE external_ref = %s ORDER BY title"
    ingest.ingest_thread(db, "teams_chat", key, "PO 4471", T0)
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at, body_text, raw, "
        "content_hash) VALUES ('teams_chat', %s, %s, %s, 'It shipped', '{}', 'h')",
        (f"{key}-2", key, T0),
    )
    ingest.ingest_thread(db, "teams_chat", key, PRIVATE, T0)
    assert db.execute(titles, (key,)).fetchall() == [("PO 4471",), ("teams_chat thread",)]
    db.rollback()


def test_a_wholly_private_chat_keeps_no_source(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]]
) -> None:
    key, saved = chat
    _since(db, "infinity")
    ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    db.execute(
        "UPDATE cmap.intake_item SET drop_reason = 'noise' WHERE external_id = %s", (f"{key}-0",)
    )
    _since(db, "-infinity")
    assert ingest.ingest_thread(db, "teams_chat", key, "t", T0) == ("empty", 0)
    assert len(saved) == 1
    live = "SELECT count(*) FROM cmap.source WHERE external_ref = %s AND retracted_at IS NULL"
    assert db.execute(live, (key,)).fetchone()[0] == 0
    db.rollback()


def test_the_stored_job_counts_and_changes_no_source(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]]
) -> None:
    key, saved = chat
    _since(db, "infinity")
    ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    db.execute(
        "UPDATE cmap.intake_thread SET ended_at = '2999-01-01' WHERE thread_key = %s", (key,)
    )
    db.commit()
    cfg = ingest.get_settings()

    def render(conn: Any, origin: str, thread: str) -> list[dict[str, Any]]:
        return ingest.stored_turns(conn, origin, thread, T0)

    def price(turns: list[dict[str, Any]], tier: str | None) -> tuple[int, float]:
        return ingest.reread_price(cfg, turns, tier)

    report = private_talk.check_stored(cfg, {"max_usd": 1, "limit": 1}, render, price)
    assert report["counts"]["reread_passages"] == 1 and report["reread_usd"] >= 0
    assert report["stopped"] == "limit" and report["usd"] == 0.0011
    assert report["kinds"] == {"health": 1} and len(report["cut_threads"]) == 1
    assert report["counts"]["cut_conversations"] == 1 and report["counts"]["left_out"] == 0
    assert len(saved) == 1
    # A second count is free, and the money limit stops before any reading.
    assert private_talk.check_stored(cfg, {"max_usd": 1, "limit": 1}, render, price)["usd"] == 0
    assert private_talk.check_stored(cfg, {"max_usd": 0}, render, price)["stopped"] == "money"
    none = {"max_usd": 1, "threads": [str(uuid4())]}
    assert private_talk.check_stored(cfg, none, render, price)["stopped"] == "done"
    db.execute("DELETE FROM cmap.intake_item WHERE thread_key = %s", (key,))
    db.execute("DELETE FROM cmap.intake_thread WHERE thread_key = %s", (key,))
    db.commit()


@pytest.mark.parametrize("answered", [True, False])
def test_the_stored_job_lists_the_conversations_it_would_leave_out(
    db: Any,
    asked: list[str],
    chat: tuple[str, list[bytes]],
    monkeypatch: pytest.MonkeyPatch,
    answered: bool,
) -> None:
    key, _ = chat
    _since(db, "infinity")
    ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    title = "UPDATE cmap.intake_thread SET title = %s WHERE thread_key = %s RETURNING id::text"
    thread = db.execute(title, (ALL_PRIVATE, key)).fetchone()[0]
    db.commit()
    line_check = private_talk.stage_chat

    def chat_down(stage: str, messages: list[dict[str, Any]], *a: Any, **k: Any) -> dict[str, Any]:
        if WHOLE in messages[0]["content"]:
            raise PrivateTalkError("no route")
        return line_check(stage, messages, *a, **k)

    if not answered:
        monkeypatch.setattr(private_talk, "stage_chat", chat_down)
    cfg = ingest.get_settings()
    try:
        report = private_talk.check_stored(
            cfg,
            {"max_usd": 1, "threads": [thread]},
            lambda conn, origin, k: ingest.stored_turns(conn, origin, k, T0),
            lambda turns, tier: ingest.reread_price(cfg, turns, tier),
        )
        listed = "whole" if answered else "unsure"
        assert report[f"{listed}_threads"] == report["cut_threads"] == [thread]
        assert report["counts"][listed] == report["counts"]["left_out"] == 1
        assert report["counts"]["reread_passages"] == 0
    finally:
        db.execute("DELETE FROM cmap.intake_item WHERE thread_key = %s", (key,))
        db.execute("DELETE FROM cmap.intake_thread WHERE thread_key = %s", (key,))
        db.commit()


def _more(db: Any, key: str, text: str) -> None:
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at, body_text, raw, "
        "content_hash) VALUES ('teams_chat', %s, %s, %s, %s, '{}', 'h')",
        (f"{key}-{uuid4()}", key, T0, text),
    )


def _close(db: Any, key: str) -> None:
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted', allowed_employee_ids = '{}', "
        "quarantine_reason = 'private_paper' WHERE external_ref = %s",
        (key,),
    )


@pytest.fixture()
def closed(db: Any, asked: list[str], chat: tuple[str, list[bytes]]) -> str:
    """A stored chat somebody closed by hand, with a message collected since."""
    key, _ = chat
    _since(db, "infinity")
    ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    _close(db, key)
    _more(db, key, "It shipped")
    return key


def _open_versions(db: Any, key: str) -> int:
    return db.execute(
        "SELECT count(*) FROM cmap.source WHERE external_ref = %s AND retracted_at IS NULL "
        "AND visibility_scope = 'workspace'",
        (key,),
    ).fetchone()[0]


def test_a_closed_chat_opens_only_with_checked_text(
    db: Any, asked: list[str], closed: str, chat: tuple[str, list[bytes]]
) -> None:
    assert ingest.ingest_thread(db, "teams_chat", closed, "t", T0)[0] == "versioned"
    assert asked and PRIVATE.encode() not in chat[1][-1]
    assert _open_versions(db, closed) == 1
    db.rollback()


def _nothing_private(monkeypatch: pytest.MonkeyPatch) -> None:
    reply = {"choices": [{"message": {"content": '{"private": []}'}}], "usage": {"cost": 0.001}}
    monkeypatch.setattr(private_talk, "stage_model", lambda *_a: "test-model")
    monkeypatch.setattr(private_talk, "stage_chat", lambda *_a, **_k: reply)


@pytest.mark.parametrize("new_message", [True, False])
def test_a_closed_chat_with_nothing_marked_stays_closed(
    db: Any, closed: str, monkeypatch: pytest.MonkeyPatch, new_message: bool
) -> None:
    if not new_message:
        db.execute(
            "DELETE FROM cmap.intake_item WHERE thread_key = %s AND body_text = 'It shipped'",
            (closed,),
        )
    db.execute("UPDATE cmap.source SET map_eligible = false WHERE external_ref = %s", (closed,))
    _nothing_private(monkeypatch)
    outcome = ingest.ingest_thread(db, "teams_chat", closed, "t", T0)[0]
    assert outcome == ("versioned" if new_message else "unchanged")
    assert _open_versions(db, closed) == 0
    now = db.execute(
        "SELECT s.quarantine_reason, s.map_eligible FROM cmap.source s "
        "JOIN cmap.intake_thread t ON t.source_id = s.id WHERE t.thread_key = %s",
        (closed,),
    ).fetchone()
    assert now == ("private_paper", False)
    db.rollback()


def test_a_cut_chat_closed_by_hand_stays_closed(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]]
) -> None:
    key, _ = chat
    _since(db, "-infinity")
    ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    _close(db, key)
    _more(db, key, "It shipped")
    assert ingest.ingest_thread(db, "teams_chat", key, "t", T0)[0] == "versioned"
    assert _open_versions(db, key) == 0
    db.rollback()


@pytest.mark.parametrize("marked", [True, False])
def test_a_closed_clickup_task_opens_only_cut(
    db: Any,
    asked: list[str],
    chat: tuple[str, list[bytes]],
    monkeypatch: pytest.MonkeyPatch,
    marked: bool,
) -> None:
    key, saved = chat
    for table in ("intake_item", "intake_thread"):
        db.execute(f"UPDATE cmap.{table} SET origin = 'clickup' WHERE thread_key = %s", (key,))
    _since(db, "infinity")
    ingest.ingest_thread(db, "clickup", key, "t", T0)
    _close(db, key)
    if not marked:
        _nothing_private(monkeypatch)
    outcome = ingest.ingest_thread(db, "clickup", key, "t", T0)[0]
    assert outcome == ("versioned" if marked else "unchanged")
    assert _open_versions(db, key) == int(marked)
    assert not marked or PRIVATE.encode() not in saved[-1]
    db.rollback()


def test_a_version_an_older_rule_passed_is_withdrawn_when_the_rule_finds_more(
    db: Any, chat: tuple[str, list[bytes]], monkeypatch: pytest.MonkeyPatch
) -> None:
    key, saved = chat
    _since(db, "-infinity")
    _nothing_private(monkeypatch)
    assert ingest.ingest_thread(db, "teams_chat", key, "t", T0)[0] == "created"
    assert PRIVATE.encode() in saved[0]
    found = private_talk.Cut(_turns(f"PO {key} ships Friday"), 1)
    monkeypatch.setattr(ingest, "drop_private", lambda *_a: found)
    assert ingest.ingest_thread(db, "teams_chat", key, "t", T0)[0] == "versioned"
    live = "SELECT count(*) FROM cmap.source WHERE external_ref = %s AND retracted_at IS NULL"
    assert db.execute(live, (key,)).fetchone()[0] == 1
    db.rollback()


@pytest.mark.parametrize("scope", ["workspace", "restricted", "quarantined"])
def test_a_source_that_is_not_open_is_not_read_for_the_map(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], scope: str
) -> None:
    key, _ = chat
    _since(db, "infinity")
    ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    source_id = db.execute(
        "UPDATE cmap.source SET visibility_scope = %s, map_eligible = true, "
        "read_state = 'extracting' WHERE external_ref = %s RETURNING id::text",
        (scope, key),
    ).fetchone()[0]
    _since(db, "now")
    db.commit()
    try:
        is_open = scope == "workspace"
        assert closed_as_private(source_id) is not is_open
        assert (_load_source(db, source_id) is not None) is is_open
        state = db.execute("SELECT read_state FROM cmap.source WHERE id = %s", (source_id,))
        assert state.fetchone()[0] == ("extracting" if is_open else "read")
        if not is_open:
            handle_classify_extract({"payload": {"source_id": source_id}})  # asks no model
            assert extract_source(source_id) == {"skipped": True}
    finally:
        db.rollback()
        db.execute("DELETE FROM cmap.intake_item WHERE thread_key = %s", (key,))
        db.execute("DELETE FROM cmap.intake_thread WHERE thread_key = %s", (key,))
        db.execute("DELETE FROM cmap.source WHERE external_ref = %s", (key,))
        db.commit()


@pytest.mark.parametrize("why", ["HTTP 402: insufficient credits", "no route"])
def test_a_closed_chat_stays_closed_without_an_answer(
    db: Any, closed: str, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    def down(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise PrivateTalkError(why)

    monkeypatch.setattr(private_talk, "stage_chat", down)
    with pytest.raises(PrivateTalkError, match=why):
        ingest.ingest_thread(db, "teams_chat", closed, "t", T0)
    assert _open_versions(db, closed) == 0
    db.rollback()


def test_a_closed_chat_stays_closed_when_the_money_is_gone(
    db: Any, asked: list[str], closed: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(private_talk, "MONTHLY_USD", 0.0)
    monkeypatch.setattr(private_talk, "_stopped_at", None)
    assert private_talk.money_stop() is None
    assert ingest.ingest_thread(db, "teams_chat", closed, "t", T0) == ("waiting", 0)
    assert _open_versions(db, closed) == 0
    assert private_talk.money_stop()
    db.rollback()


def test_once_the_answers_are_kept_no_money_is_needed(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]], monkeypatch: pytest.MonkeyPatch
) -> None:
    key, _ = chat
    _since(db, "-infinity")
    assert ingest.ingest_thread(db, "teams_chat", key, "t", T0)[0] == "created"
    monkeypatch.setattr(private_talk, "MONTHLY_USD", 0.0)
    assert ingest.ingest_thread(db, "teams_chat", key, "t", T0)[0] == "unchanged"
    db.rollback()


def test_a_page_keeps_its_business_passages(db: Any, asked: list[str]) -> None:
    page = [PRIVATE, f"{PRIVATE} PO 4471 ships.", "Steps: open the file"]
    assert private_talk.business_of_page(db, page) == {1: "PO 4471 ships.", 2: "Steps: open the file"}
    db.rollback()


def test_the_stored_run_cuts_what_the_check_found(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]]
) -> None:
    key, saved = chat
    _since(db, "infinity")
    ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    thread = str(
        db.execute("SELECT id FROM cmap.intake_thread WHERE thread_key = %s", (key,)).fetchone()[0]
    )
    insert = "INSERT INTO cmap.job (kind, payload, state) VALUES (%s, %s, %s) RETURNING id"
    checked, job = (
        db.execute(insert, (kind, json.dumps(payload), state)).fetchone()[0]
        for kind, payload, state in (
            (private_talk.KIND, {}, "running"),
            (ingest.CUT_KIND, {}, "running"),
        )
    )
    db.commit()
    try:
        private_talk.handle_check_private_messages(
            {"id": checked, "payload": {"max_usd": 1, "threads": [thread]}}
        )
        work = {"id": job, "payload": {"from_job": str(checked)}}
        with pytest.raises(ValueError):
            ingest.handle_cut_private_messages(work)  # the check has not finished
        db.execute("UPDATE cmap.job SET state = 'done' WHERE id = %s", (checked,))
        db.commit()
        ingest.handle_cut_private_messages(work)
        assert PRIVATE.encode() not in saved[-1] and len(saved) == 2
        report = db.execute("SELECT payload->'report' FROM cmap.job WHERE id = %s", (job,))
        assert report.fetchone()[0] == {"versioned": 1, "end": 1, "of": 1}
        assert _open_versions(db, key) == 1
    finally:
        db.rollback()
        db.execute("DELETE FROM cmap.job WHERE id = ANY(%s)", ([checked, job],))
        db.execute(
            "DELETE FROM cmap.job WHERE kind = 'read_source' AND payload->>'source_id' IN "
            "(SELECT id::text FROM cmap.source WHERE external_ref = %s)",
            (key,),
        )
        db.execute("DELETE FROM cmap.intake_item WHERE thread_key = %s", (key,))
        db.execute("DELETE FROM cmap.intake_thread WHERE thread_key = %s", (key,))
        db.commit()


@pytest.mark.parametrize("answered", [True, False])
def test_a_closed_old_chat_changed_only_by_the_password_step(
    db: Any,
    asked: list[str],
    chat: tuple[str, list[bytes]],
    monkeypatch: pytest.MonkeyPatch,
    answered: bool,
) -> None:
    from brain.intake.passwords import Removed

    key, saved = chat
    _since(db, "infinity")
    ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    _close(db, key)

    def cut(rows: list[dict[str, Any]], _conn: Any = None) -> Removed:
        for row in rows:
            row["body_text"] = row["body_text"].replace("Friday", "[password removed]")
        return Removed(1, True)

    monkeypatch.setattr(ingest, "strip_passwords", cut)
    if answered:
        assert ingest.ingest_thread(db, "teams_chat", key, "t", T0)[0] == "versioned"
        assert PRIVATE.encode() not in saved[-1]
        assert _open_versions(db, key) == 1
    else:

        def down(*_a: Any, **_k: Any) -> dict[str, Any]:
            raise PrivateTalkError("no route")

        monkeypatch.setattr(private_talk, "stage_chat", down)
        with pytest.raises(PrivateTalkError):
            ingest.ingest_thread(db, "teams_chat", key, "t", T0)
        assert _open_versions(db, key) == 0
    db.rollback()


def test_an_unusable_answer_is_not_asked_for_again_under_the_lock(
    db: Any, chat: tuple[str, list[bytes]], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []

    def nothing(*_a: Any, **_k: Any) -> dict[str, Any]:
        calls.append(1)
        return {"choices": [{"message": {"content": "no"}}]}

    monkeypatch.setattr(private_talk, "stage_model", lambda *_a: "test-model")
    monkeypatch.setattr(private_talk, "stage_chat", nothing)
    _since(db, "-infinity")
    assert ingest.ingest_thread(db, "teams_chat", chat[0], "t", T0) == ("empty", 0)
    assert len(calls) == 2  # one question, tried twice
    db.rollback()


def test_one_waiting_chat_does_not_hold_up_the_others(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix = f"synthetic-{uuid4()}"
    for name in ("a", "b"):
        db.execute(
            "INSERT INTO cmap.intake_thread (origin, thread_key, title, verdict, ingested_at) "
            "VALUES ('teams_chat', %s, 't', 'kept', '2000-01-01')",
            (f"{prefix}-{name}",),
        )
    db.commit()
    seen: list[str] = []

    def one(_conn: Any, _origin: str, key: str, *_a: Any, **_k: Any) -> tuple[str, int]:
        seen.append(key)
        return ("waiting" if len(seen) == 1 else "unchanged"), 0

    monkeypatch.setattr(ingest, "ingest_thread", one)
    settings = ingest.get_settings().model_copy(update={"brain_intake_max_usd": 5.0})
    try:
        counts = ingest.run(
            settings, "teams_chat", thread_prefix=prefix, run_gate=False
        )
        assert (counts["waiting"], counts["unchanged"]) == (1, 1)
        assert "stopped_at_cap" not in counts
        unmarked = db.execute(
            "SELECT thread_key FROM cmap.intake_thread WHERE starts_with(thread_key, %s) "
            "AND ingested_at = '2000-01-01'",
            (prefix,),
        ).fetchall()
        assert unmarked == [(seen[0],)]
    finally:
        db.rollback()
        db.execute("DELETE FROM cmap.intake_thread WHERE starts_with(thread_key, %s)", (prefix,))
        db.commit()


def test_a_walk_leaves_a_held_chat_alone_even_when_held_after_it_started(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix = f"synthetic-{uuid4()}"
    hold = "UPDATE cmap.intake_thread SET ingested_at = '2999-01-01' WHERE thread_key = %s"
    for n, name in enumerate(("first", "during", "later", "before")):
        db.execute(
            "INSERT INTO cmap.intake_thread (origin, thread_key, title, verdict, ingested_at) "
            "VALUES ('teams_chat', %s, 't', 'kept', '2000-01-01'::timestamptz + %s * interval '1 day')",
            (f"{prefix}-{name}", n),
        )
    db.execute(hold, (f"{prefix}-before",))
    db.commit()
    seen: list[str] = []

    def one(_conn: Any, _origin: str, key: str, *_a: Any, **_k: Any) -> tuple[str, int]:
        seen.append(key.removeprefix(f"{prefix}-"))
        if seen == ["first"]:  # someone holds two while the walk is at work
            db.execute(hold, (f"{prefix}-during",))
            db.execute(hold, (f"{prefix}-first",))
            db.commit()
        return "unchanged", 0

    monkeypatch.setattr(ingest, "ingest_thread", one)
    try:
        cfg = ingest.get_settings().model_copy(update={"brain_intake_max_usd": 1.0})
        counts = ingest.run(cfg, "teams_chat", thread_prefix=prefix, run_gate=False)
        assert seen == ["first", "later"]
        assert (counts["held"], counts["unchanged"]) == (1, 2)
        held = db.execute(
            "SELECT count(*) FROM cmap.intake_thread WHERE starts_with(thread_key, %s) "
            "AND ingested_at = '2999-01-01'",
            (prefix,),
        ).fetchone()[0]
        assert held == 3  # the walk kept the date of all three
    finally:
        db.rollback()
        db.execute("DELETE FROM cmap.intake_thread WHERE starts_with(thread_key, %s)", (prefix,))
        db.commit()


def test_a_chat_back_at_an_earlier_version_still_leads_to_the_one_between(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]]
) -> None:
    key, saved = chat
    _since(db, "infinity")

    def version() -> tuple[str, str]:
        outcome, _ = ingest.ingest_thread(db, "teams_chat", key, "t", T0)
        current = "SELECT source_id::text FROM cmap.intake_thread WHERE thread_key = %s"
        return outcome, db.execute(current, (key,)).fetchone()[0]

    _, first = version()
    _more(db, key, "It shipped")
    outcome, between = version()
    assert outcome == "versioned" and between != first
    db.execute(
        "DELETE FROM cmap.intake_item WHERE thread_key = %s AND body_text = 'It shipped'", (key,)
    )
    assert version() == ("unchanged", first)
    links = db.execute(
        "SELECT source_id::text, supersedes_source_id::text FROM cmap.source_version "
        "WHERE source_id = ANY(%s::uuid[])",
        ([first, between],),
    ).fetchall()
    assert links == [(first, between)]

    # So a cut withdraws them both.
    _since(db, "-infinity")
    assert version()[0] == "versioned"
    assert _open_versions(db, key) == 1 and len(saved) == 3
    db.rollback()


def test_old_copies_are_withdrawn_when_covered_and_cut_when_not(
    db: Any, asked: list[str], chat: tuple[str, list[bytes]]
) -> None:
    """Sources that no conversation leads to, as #520 found them."""
    key, saved = chat
    _since(db, "infinity")
    ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    current, stored = db.execute(
        "SELECT id::text, storage_path FROM cmap.source WHERE external_ref = %s", (key,)
    ).fetchone()
    turns = json.loads(ingest.storage_mod.get_storage().download(stored))
    business = next(t for t in turns if PRIVATE not in t["text"])
    private = next(t for t in turns if PRIVATE in t["text"])

    def copy(*said: dict[str, Any], read: bool = True) -> str:
        source_id = ingest.store_version(
            db,
            json.dumps(said).encode(),
            origin="teams_chat",
            key=f"old-{key}",
            title="t",
            day=T0.date(),
            routing=("full", True),
            audience=("workspace", None, None),
        )
        if read:
            passage(source_id)
        return source_id

    def passage(source_id: str) -> None:
        db.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, 0, '{}', 'x', 1)",
            (source_id,),
        )

    passage(current)
    covered, changed = copy(business), copy(private, business)
    mixed = copy({**business, "text": f"PO {key} ships Monday"}, private)
    others = [
        copy({**business, "timestamp": "2020-01-01T00:00:00+00:00"}),
        copy({**business, "speaker": "Somebody else"}),
    ]
    never_read = copy(business, business, read=False)
    copies = [covered, changed, mixed, *others, never_read, current]
    insert = "INSERT INTO cmap.job (kind, payload, state) VALUES (%s, '{}', 'running') RETURNING id"
    checked, job = (
        db.execute(insert, (kind,)).fetchone()[0] for kind in (private_talk.KIND, ingest.CUT_KIND)
    )
    db.commit()

    def check(**limits: Any) -> dict[str, Any]:
        payload = {"max_usd": 1, "old_copies": copies, **limits}
        private_talk.handle_check_private_messages({"id": checked, "payload": payload})
        db.rollback()  # to see what the job committed
        report = "SELECT payload->'report' FROM cmap.job WHERE id = %s"
        return db.execute(report, (checked,)).fetchone()[0]

    def open_ids(external_ref: str) -> set[str]:
        rows = db.execute(
            "SELECT id::text FROM cmap.source WHERE external_ref = %s AND retracted_at IS NULL",
            (external_ref,),
        ).fetchall()
        return {row[0] for row in rows}

    try:
        listed = check(limit=0)
        assert listed["covered"] == {covered: current, changed: current}
        assert set(listed["threads"]) == {mixed, *others} and asked == []

        report = check()
        assert report["cut_threads"] == [mixed] and report["counts"]["conversations"] == 3
        db.execute("UPDATE cmap.job SET state = 'done' WHERE id = %s", (checked,))
        db.commit()
        # One was covered at the time of the check and is not any more.
        ingest.storage_mod.get_storage().upload(
            stored, json.dumps([business]).encode(), "application/json"
        )
        ingest.handle_cut_private_messages({"id": job, "payload": {"from_job": str(checked)}})
        done = db.execute("SELECT payload->'report' FROM cmap.job WHERE id = %s", (job,))
        outcomes = {"withdrawn": 1, "no_longer_covered": 1, "versioned": 1}
        assert done.fetchone()[0] == {**outcomes, "end": 3, "of": 3}
        replaced = "SELECT replaced_by::text FROM cmap.source WHERE id = %s"
        assert db.execute(replaced, (covered,)).fetchone()[0] == current
        assert open_ids(key) == {current}
        left = open_ids(f"old-{key}")
        assert left >= {changed, *others, never_read} and not left & {covered, mixed}
        assert len(left) == 5  # with the clean version
        assert PRIVATE.encode() not in saved[-1] and b"ships Monday" in saved[-1]
    finally:
        db.rollback()
        both = ([key, f"old-{key}"],)
        db.execute("DELETE FROM cmap.job WHERE id = ANY(%s)", ([checked, job],))
        db.execute(
            "DELETE FROM cmap.job WHERE payload->>'source_id' IN "
            "(SELECT id::text FROM cmap.source WHERE external_ref = ANY(%s))",
            both,
        )
        db.execute("DELETE FROM cmap.intake_item WHERE thread_key = %s", (key,))
        db.execute("DELETE FROM cmap.intake_thread WHERE thread_key = %s", (key,))
        db.execute("DELETE FROM cmap.source WHERE external_ref = ANY(%s)", both)
        db.commit()
