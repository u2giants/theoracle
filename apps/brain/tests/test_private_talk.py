"""Private talk never reaches Oracle; the business around it does. Every line here is invented."""

from __future__ import annotations

import json
import re
from typing import Any
from unittest.mock import MagicMock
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
        asks = 2 if said == "no answer" else 3  # an unusable reply is tried twice, not kept
        assert len(calls) == asks
        assert drop_private(db, turns, origin) == result
        assert len(calls) == (4 if said == "no answer" else 3)
    db.rollback()


@pytest.mark.parametrize(
    ("said", "stays"),
    [
        ("lines whole lines", True),
        ("unsure lines lines", True),
        ("whole lines whole", False),
        ("lines unsure unsure", False),
        ("lines whole unsure", False),
    ],
)
def test_most_of_three_answers_decide_and_a_split_is_listed(
    db: Any,
    asked: list[str],
    chat: tuple[str, list[bytes]],
    monkeypatch: pytest.MonkeyPatch,
    said: str,
    stays: bool,
) -> None:
    line_check = private_talk.stage_chat
    left = said.split()

    def replies(stage: str, messages: list[dict[str, Any]], *a: Any, **k: Any) -> dict[str, Any]:
        if WHOLE not in messages[0]["content"]:
            return line_check(stage, messages, *a, **k)
        return {"choices": [{"message": {"content": json.dumps({"answer": left.pop(0)})}}]}

    key, _ = chat
    _since(db, "infinity")
    ingest.ingest_thread(db, "teams_chat", key, "t", T0)
    title = "UPDATE cmap.intake_thread SET title = %s WHERE thread_key = %s RETURNING id::text"
    thread = db.execute(title, (f"Week {uuid4()}", key)).fetchone()[0]
    db.commit()
    monkeypatch.setattr(private_talk, "stage_chat", replies)
    cfg = ingest.get_settings()
    try:
        for _ in range(2):  # the second run asks nothing and lists it again
            report = private_talk.check_stored(
                cfg,
                {"max_usd": 1, "threads": [thread]},
                lambda conn, origin, k: ingest.stored_turns(conn, origin, k, T0),
                lambda turns, tier: ingest.reread_price(cfg, turns, tier),
            )
            assert left == []
            assert report["split_threads"] == report["cut_threads"] == [thread]
            assert report["counts"]["left_out"] == (0 if stays else 1)
    finally:
        db.execute("DELETE FROM cmap.intake_item WHERE thread_key = %s", (key,))
        db.execute("DELETE FROM cmap.intake_thread WHERE thread_key = %s", (key,))
        db.commit()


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


def _marked(*texts: str, marks: dict[str, str], copies: bool = True) -> list[str]:
    """What is left when the model marked the first line that holds each of these words."""
    turns = _turns(*texts)
    lines = private_talk._lines(turns)
    asked = questions(turns, "email", lines=lines)
    found = {next(i for i, x in enumerate(lines) if w in x[2]): k for w, k in marks.items()}
    answers = {q.sha: {i: k for i, k in found.items() if q.first <= i <= q.last} for q in asked}
    return [t["text"] for t in private_talk.cut(turns, asked, answers, copies=copies).turns]


@pytest.mark.parametrize(
    ("said", "kind"),
    [
        ("Kim's pay stub for May is ready.", "pay"),
        ("Pat applied for the design job.", "job"),
        ("Please sign the settlement with Pat.", "legal"),
    ],
)
def test_a_link_beside_a_private_paper_goes(said: str, kind: str) -> None:
    assert _marked(f"{said}\nOpen it here: {LINK}\nBye", marks={said: kind}) == ["Bye"]


def test_a_link_to_samples_or_artwork_stays() -> None:
    address = "Send the samples to my flat, 5 Invented Street."
    files = f"Files are here {LINK}/art"
    assert _marked(f"{address}\n{files}", marks={address: "legal"}) == [files]
    # A pay stub on top of an older message about artwork: only its own link goes.
    quoted = f"From: Lee Example\nSubject: Artwork\n{files}\n8.14.2026 Lee: new box {LINK}/box"
    mail = f"Kim's pay stub\n{LINK}/stub\n{quoted}"
    assert _marked(mail, marks={"pay stub": "pay"}) == [quoted]


def test_the_other_copies_of_a_private_line_go_too() -> None:
    private = "My own tax return shows a refund of $4,321.00 this year."
    mail = f"{private}\nThanks!\nKim"
    reply = f"PO 4471 ships Friday.\nThanks!\nKim\n> {private}\n> Thanks!\n> Kim"
    marks = {private: "tax", "Thanks!": "tax", "Kim": "tax"}
    assert _marked(mail, reply, marks=marks) == ["PO 4471 ships Friday.\nThanks!\nKim"]
    assert _marked(mail, reply, marks=marks, copies=False)[-1].count(private) == 1


def test_a_short_or_general_line_is_no_copy() -> None:
    first = "Thank you for your email.\nKim Example\n12/21/2026\nPO 4471"
    marks = {"Thank you": "tax", "Kim Example": "tax", "12/21": "pay"}
    assert _marked(first, "Ship it", first, marks=marks) == ["PO 4471", "Ship it", first]


def test_a_login_code_and_a_private_amount_go_in_every_copy() -> None:
    marks = {"094601": "password", "$6,897.00": "pay"}
    assert _marked("094601\n$6,897.00\nOk", "Your code:\n094601\n$6,897.00", marks=marks) == [
        "Ok",
        "Your code:",
    ]


def test_a_line_marked_once_among_many_copies_is_business() -> None:
    ask = "Please send two samples to my place as soon as you can."
    assert _marked(ask, *[f"{ask} {n}\n{ask}" for n in range(11)], marks={ask: "legal"}) == [
        f"{ask} {n}\n{ask}" for n in range(11)
    ]
    assert _marked(ask, f"PO 4471\n{ask}", marks={ask: "legal"}) == ["PO 4471"]


def test_the_link_beside_a_repeated_private_line_goes_too() -> None:
    private = "My own tax return shows a refund of $4,321.00 this year."
    mail = f"{private}\nThe papers are here: {LINK}/papers"
    reply = f"PO 4471 ships Friday.\n{mail}"
    # The model marked the first message only. The artwork of another message stays.
    art = f"The artwork is here: {LINK}/art"
    assert _marked(mail, reply, art, marks={private: "tax"}) == ["PO 4471 ships Friday.", art]


def test_what_a_freelancer_charges_goes_in_every_copy() -> None:
    marks = {"$85.00": "freelance", "I charge": "freelance"}
    # The sentence is marked once among many copies, and still goes.
    said = "I charge 45 an hour for the drawings."
    replies = [f"PO {n}\n{said}\n$85.00" for n in range(4471, 4483)]
    assert _marked(f"{said}\n$85.00\nOk", *replies, marks=marks) == [
        "Ok",
        *[f"PO {n}" for n in range(4471, 4483)],
    ]
    # A bare number can be a quantity, and a sentence without a number states no price.
    text = "85\nKim can draw the new box for us."
    marks = {"85": "freelance", "Kim can": "freelance"}
    assert _marked(text, *[text] * 12, marks=marks) == [text] * 12


def test_an_amount_a_freelancer_charges_goes_whatever_stands_around_it() -> None:
    mail = "I can draw it for $85 an hour.\nOk"
    copies = "$85/hour\nUSD 85\nMy rate is $85\n85.00 USD\n85 per hour is fine"
    others = "Please generate us 85 images.\nPO 85\n85 pcs\n$850\n$85.50 per carton\n85% now"
    assert _marked(mail, copies, others, marks={"I can draw": "freelance"}) == ["Ok", others]
    # The same amount beside another private matter is no charge of a freelancer.
    leave = "Kim is ill and paid $85 for it."
    assert _marked(leave, "The sample costs $85.", marks={"Kim is ill": "health"}) == [
        "The sample costs $85."
    ]


def test_a_bare_number_of_a_freelancer_goes_only_beside_a_copy() -> None:
    said = "The drawings for the new box cost this much:"
    mail = f"{said}\n120000\nOk"
    marks = {said: "freelance", "120000": "freelance"}
    order = "Order quantity:\n120000"
    # The sentence is marked in one of two places, so its copy goes with the number below it.
    texts = (mail, order, f"PO 4471\n{said} 7\n120000")
    assert _marked(*texts, marks={"120000": "freelance"}) == [f"{said}\nOk", *texts[1:]]
    said = "The 3 drawings for the new box cost this much:"
    mail, marks = f"{said}\n120000\nOk", {said: "freelance", "120000": "freelance"}
    assert _marked(mail, order, f"PO 4471\n{said}\n120000", marks=marks) == ["Ok", order, "PO 4471"]


def test_a_private_telephone_number_goes_in_every_copy() -> None:
    mail = "5 Invented Street\nKim\n13800001234"
    replies = ["Ship it here:\nKim\n13800001234", "PO 4471\nKim, +86 138-0000-1234 is new"]
    marks = {"5 Invented": "legal", "13800001234": "legal"}
    # The name alone stays.
    assert _marked(mail, *replies, marks=marks) == ["Kim", "Ship it here:\nKim", "PO 4471"]
    # Chinese stands right against the number, before and after it.
    chinese = "PO 4471\n请联系13800001234收"
    assert _marked(mail, chinese, marks=marks) == ["Kim", "PO 4471"]
    assert _marked("At home: 请联系13800001234收", replies[0], marks={"At home": "health"}) == [
        "Ship it here:\nKim"
    ]


def test_chinese_label_touching_a_private_number_is_no_signature() -> None:
    call = "At home: 13800001234"
    marks = {"At home": "health"}
    reply = "PO 4471\nCall +86 138-0000-1234"
    assert _marked(call, "手机13800001234", reply, marks=marks) == ["PO 4471"]
    signature = "Lee Example\nInvented Frames Inc\n手机：13800001234"
    assert _marked(call, signature, reply, marks=marks) == [signature, reply]


def test_a_number_that_is_no_private_telephone_number_stays(caplog: Any) -> None:
    marks = {"at home": "health"}
    call = "Kim is ill at home, call 212-555-0123."
    signature = "Lee Example\nInvented Frames Inc\nTel: 212.555.0123"
    assert _marked(call, "Call 212 555 0123.", signature, marks=marks) == ["Call 212 555 0123.", signature]
    assert "1 marked number(s) also stand in a signature" in caplog.text
    # Below a marked line a label makes no signature.
    assert _marked(f"{call}\nMobile: 2125550123\nOk", marks=marks) == ["Ok"]
    # Amounts, dates, short numbers, and numbers of a link or a code are none.
    others = "$1,234,567.00\n12-31-2026\nPO 123456\nMQZ481234567\nPolicy 2013945158"
    marked = f"At home: {others.replace(chr(10), ' ')} {LINK}?policy=2013945158"
    marked = marked.replace("Policy 2013945158 ", "")
    assert _marked(marked, others, marks={"At home": "health"}) == [others]


@pytest.mark.parametrize(
    "order",
    ["PO 12345678", "P.O #12345678", "Order number 1234567890", "Invoice: 1234567890", "订单号12345678"],
)
def test_an_order_number_in_a_marked_line_is_no_telephone_number(order: str) -> None:
    call = f"Kim is ill at home, call 212-555-0123 about {order}."
    texts = (call, f"{order} ships Friday.", "Order lunch, 212 555 0123")
    assert _marked(*texts, marks={"at home": "health"}) == [texts[1]]


def test_the_word_design_is_no_signature() -> None:
    address = "Send the samples to my flat, 5 Invented Street."
    art = f"The design files are here {LINK}/art"
    assert _marked(f"{address}\n{art}", marks={address: "legal"}) == [art]
    sign = f"Please e-sign it here {LINK}/sign"
    assert _marked(f"{address}\nOk\n{sign}", marks={address: "legal"}) == ["Ok"]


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

    # A whole-conversation exclusion must also withdraw both previously cut versions.
    assert ingest.ingest_thread(db, "teams_chat", key, ALL_PRIVATE, T0) == ("empty", 0)
    assert db.execute(live, (key,)).fetchone()[0] == 0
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
    assert report["stopped"] == "limit" and report["usd"] == 0.0013  # three answers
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
        assert report["split_threads"] == []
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


def test_only_a_cut_from_the_closed_version_can_reopen_it(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = MagicMock()
    conn.execute.return_value.fetchone.side_effect = [(False,), ("t", "old")] * 2
    store = MagicMock()
    store.download.return_value = json.dumps(_turns(PRIVATE, "Ship it"))
    monkeypatch.setattr(ingest.storage_mod, "get_storage", lambda: store)
    before = ingest._sentences(_turns(PRIVATE, "Ship it", PAPER))
    new_only = before - ingest._sentences(_turns(PRIVATE, "Ship it"))
    assert ingest._stays_closed(conn, "old", new_only)
    assert not ingest._stays_closed(conn, "old", before - ingest._sentences(_turns("Ship it")))


def test_a_subject_is_the_same_in_a_reply() -> None:
    def subject(text: str) -> set[ingest.Sentence]:
        return ingest._sentences(private_talk.with_title([], text))

    assert subject("RE: Kim is ill") == subject("Kim is ill") != subject("PO 4471")


def test_an_earlier_cut_is_withdrawn_only_if_it_still_holds_private_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = MagicMock()
    conn.execute.return_value.fetchall.return_value = [("partial", True), ("clean", True)]
    conn.execute.return_value.fetchone.side_effect = [("t", "partial"), ("t", "clean")]
    store = MagicMock()
    store.download.side_effect = [
        json.dumps({"turns": _turns("Ship it", PRIVATE)}), json.dumps({"turns": _turns("Ship it")})
    ]
    monkeypatch.setattr(ingest.storage_mod, "get_storage", lambda: store)
    monkeypatch.setattr(ingest, "thread_source_ids", lambda *_: ["partial", "clean", "new"])
    withdraw = MagicMock()
    monkeypatch.setattr(ingest, "retract_or_delete_source_data", withdraw)
    ingest._withdraw_uncut(conn, "email", "key", "new", ingest._sentences(_turns(PRIVATE)))
    withdraw.assert_called_once_with(conn, ["partial"], cut_by={"partial": "new"})
    ingest._withdraw_uncut(conn, "email", "key", None)
    withdraw.assert_called_with(conn, ["partial", "clean"], cut_by=None)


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
            audience=("workspace", [], None),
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
    db.execute(  # as if the copy had replaced the conversation; the other is only proposed
        "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, decided_at) "
        "VALUES (%s, %s, 'intake_update', now()), (%s, %s, 'intake_update', NULL)",
        (covered, current, others[0], current),
    )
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
        newer = "SELECT source_id::text FROM cmap.source_version WHERE supersedes_source_id = %s"
        assert db.execute(newer, (current,)).fetchall() == [(others[0],)]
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


def test_ingest_releases_lock_before_rechecking_changed_turns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import contextmanager
    from types import SimpleNamespace

    class _Conn:
        def __init__(self, p: _Pool) -> None:
            self.p = p

        def commit(self) -> None:
            self.p.lock_held = False

        def rollback(self) -> None:
            self.p.lock_held = False
            self.p.rollbacks += 1

        def execute(self, sql: str, _params: Any = None) -> Any:
            if "pg_advisory_xact_lock" in sql:
                self.p.lock_held = True
                return SimpleNamespace(fetchone=lambda: (None,), fetchall=lambda: [])
            if "COALESCE(sum(usd), 0)" in sql:
                return SimpleNamespace(fetchone=lambda: (0.0,), fetchall=lambda: [])
            if "FROM cmap.private_check" in sql and sql.startswith("SELECT"):
                return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])
            if "private_talk_since" in sql:
                return SimpleNamespace(fetchone=lambda: (True,), fetchall=lambda: [])
            if "FROM cmap.intake_thread" in sql and sql.startswith("SELECT verdict, source_id"):
                return SimpleNamespace(fetchone=lambda: ("kept", None), fetchall=lambda: [])
            if "mandatory_erasure" in sql:
                return SimpleNamespace(fetchone=lambda: (False,), fetchall=lambda: [])
            if "FROM cmap.source WHERE sha256" in sql:
                return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])

    class _Pool:
        def __init__(self) -> None:
            self.open = 0
            self.lock_held = False
            self.rollbacks = 0

        @contextmanager
        def connection(self):
            self.open += 1
            try:
                yield _Conn(self)
            finally:
                self.lock_held = False
                self.open -= 1

    def make_items(text: str) -> list[dict[str, Any]]:
        return [
            {
                "id": "m1",
                "author_ref": "a",
                "sent_at": T0,
                "body_text": text,
                "raw": {},
                "drop_reason": None,
                "collected_at": T0,
                "files": None,
            }
        ]

    pool = _Pool()
    seen: list[tuple[int, bool, str]] = []
    uploaded: list[bytes] = []
    reads = 0

    class _Store:
        def upload(self, _path: str, data: bytes, _ctype: str) -> None:
            uploaded.append(data)

    def changing_once(_conn: Any, _origin: str, _key: str) -> list[dict[str, Any]]:
        nonlocal reads
        reads += 1
        return make_items(
            "PO 4471 ships Friday." if reads == 1 else f"PO 4471 ships Monday.\n{PRIVATE}"
        )

    def fake_chat(_stage: str, messages: list[dict[str, Any]], *_a: Any, **_k: Any) -> dict[str, Any]:
        prompt = messages[0]["content"]
        seen.append((pool.open, pool.lock_held, prompt))
        if WHOLE in prompt:  # the question about the whole conversation
            return {"choices": [{"message": {"content": '{"answer": "lines"}'}}], "usage": {"cost": 0.001}}
        found = [
            {"first": int(n), "last": int(n), "kind": "health"}
            for n, line in re.findall(r"^\[(\d+)\] (.*)$", prompt.split("<<<\n")[1], re.M)
            if PRIVATE in line
        ]
        return {"choices": [{"message": {"content": json.dumps({"private": found})}}], "usage": {"cost": 0.001}}

    monkeypatch.setattr(ingest, "get_pool", lambda *a, **k: pool)
    monkeypatch.setattr(private_talk, "get_pool", lambda *a, **k: pool)
    monkeypatch.setattr(private_talk, "stage_model", lambda *_a: "test-model")
    monkeypatch.setattr(private_talk, "stage_chat", fake_chat)
    monkeypatch.setattr(private_talk, "MONTHLY_USD", 30.0)
    monkeypatch.setattr(ingest, "_items", changing_once)
    monkeypatch.setattr(ingest.storage_mod, "get_storage", _Store)

    outcome, _ = ingest.ingest_thread(None, "teams_chat", "k1", "t", T0)
    assert outcome == "created"
    assert pool.rollbacks == 1
    assert len(seen) == 5  # both versions, then three times the whole conversation
    assert all(op == 0 and not held for op, held, _ in seen)
    assert "Monday" in seen[1][2]
    assert uploaded and PRIVATE.encode() not in uploaded[-1] and b"Monday" in uploaded[-1]

    # When turns keep changing across both attempts, give up cleanly as "waiting".
    pool2 = _Pool()
    seen.clear()
    uploaded.clear()
    counter = 0

    def always_changing(_conn: Any, _origin: str, _key: str) -> list[dict[str, Any]]:
        nonlocal counter
        counter += 1
        return make_items(f"PO 4471 revision {counter}")

    monkeypatch.setattr(ingest, "get_pool", lambda *a, **k: pool2)
    monkeypatch.setattr(private_talk, "get_pool", lambda *a, **k: pool2)
    monkeypatch.setattr(ingest, "_items", always_changing)
    assert ingest.ingest_thread(None, "teams_chat", "k1", "t", T0) == ("waiting", 0)
    assert len(seen) == ingest.MAX_RECHECK_ATTEMPTS
    assert all(op == 0 and not held for op, held, _ in seen)
    assert pool2.open == 0 and not pool2.lock_held and uploaded == []


def test_money_stop_leaves_zero_open_connections(monkeypatch: pytest.MonkeyPatch) -> None:
    from contextlib import contextmanager
    from types import SimpleNamespace

    class _Conn:
        def commit(self) -> None:
            pass

        def rollback(self) -> None:
            pass

        def execute(self, sql: str, _params: Any = None) -> Any:
            if "COALESCE(sum(usd), 0)" in sql:
                return SimpleNamespace(fetchone=lambda: (0.0,), fetchall=lambda: [])
            if "FROM cmap.private_check" in sql:
                return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])
            if "private_talk_since" in sql:
                return SimpleNamespace(fetchone=lambda: (True,), fetchall=lambda: [])
            if "mandatory_erasure" in sql:
                return SimpleNamespace(fetchone=lambda: (False,), fetchall=lambda: [])
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])

    class _Pool:
        def __init__(self) -> None:
            self.open = 0

        @contextmanager
        def connection(self):
            self.open += 1
            try:
                yield _Conn()
            finally:
                self.open -= 1

    pool = _Pool()
    chat_calls: list[int] = []
    monkeypatch.setattr(private_talk, "get_pool", lambda *a, **k: pool)
    monkeypatch.setattr(ingest, "get_pool", lambda *a, **k: pool)
    monkeypatch.setattr(private_talk, "stage_model", lambda *_a: "test-model")
    monkeypatch.setattr(private_talk, "stage_chat", lambda *_a, **_k: chat_calls.append(1))
    monkeypatch.setattr(private_talk, "MONTHLY_USD", 0.0)
    monkeypatch.setattr(private_talk, "_stopped_at", None)
    monkeypatch.setattr(
        ingest,
        "_items",
        lambda *_a: [
            {
                "id": "m1",
                "author_ref": "a",
                "sent_at": T0,
                "body_text": "PO 4471 ships.",
                "raw": {},
                "drop_reason": None,
                "collected_at": T0,
                "files": None,
            }
        ],
    )

    assert private_talk.drop_private(None, _turns("PO 4471 ships."), "email") is None
    assert pool.open == 0
    assert private_talk.business_of_page(None, ["PO 4471 ships."]) is None
    assert pool.open == 0
    assert ingest.ingest_thread(None, "teams_chat", "k1", "t", T0) == ("waiting", 0)
    assert pool.open == 0

    # The line answer is cached, but the whole-conversation question still costs money.
    turns = _turns(PRIVATE, "PO 4471 ships.")
    cached = {questions(turns, "email")[0].sha: {0: "health"}}
    monkeypatch.setattr(private_talk, "kept_answers", lambda *_: cached)
    monkeypatch.setattr(private_talk, "_stopped_at", None)
    assert drop_private(None, turns, "email") is None
    assert drop_private(_Conn(), turns, "email") is None
    assert pool.open == 0
    assert chat_calls == []
    assert private_talk.money_stop()


def test_private_talk_caches_prompt_reuses_lines_and_batches_inserts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import hashlib
    from contextlib import contextmanager
    from types import SimpleNamespace

    inserts: list[tuple[str, Any]] = []

    class _Conn:
        def commit(self) -> None:
            pass

        def execute(self, sql: str, params: Any = None) -> Any:
            if sql.startswith("INSERT INTO cmap.private_check"):
                inserts.append((sql, params))
            if "COALESCE(sum(usd), 0)" in sql:
                return SimpleNamespace(fetchone=lambda: (0.0,), fetchall=lambda: [])
            if "FROM cmap.private_check" in sql and sql.startswith("SELECT"):
                return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])
            if "FROM cmap.intake_thread" in sql:
                return SimpleNamespace(fetchall=lambda: [("t1", "teams_chat", "k1", T0, "subj", None)])
            return SimpleNamespace(fetchone=lambda: None, fetchall=lambda: [])

    class _Pool:
        @contextmanager
        def connection(self):
            yield _Conn()

    def fake_chat(_stage: str, messages: list[dict[str, Any]], *_a: Any, **_k: Any) -> dict[str, Any]:
        prompt = messages[0]["content"]
        if WHOLE in prompt:  # the question about the whole conversation
            return {"choices": [{"message": {"content": '{"answer": "lines"}'}}], "usage": {"cost": 0.001}}
        found = [
            {"first": int(n), "last": int(n), "kind": "health"}
            for n, line in re.findall(r"^\[(\d+)\] (.*)$", prompt.split("<<<\n")[1], re.M)
            if PRIVATE in line
        ]
        return {"choices": [{"message": {"content": json.dumps({"private": found})}}], "usage": {"cost": 0.001}}

    turns = _turns(*[f"Line {n} about PO 4471" for n in range(45)], PRIVATE)
    private_talk._prompt_template.cache_clear()
    asked_1 = questions(turns, "email")
    asked_2 = questions(turns, "email")
    assert private_talk._prompt_template.cache_info().hits >= 1
    assert [q.sha for q in asked_1] == [q.sha for q in asked_2]
    # Verify hash matches uncached PROMPT_PATH read verbatim.
    raw_template = private_talk.PROMPT_PATH.read_text(encoding="utf-8").replace("{{what}}", private_talk.ORIGINS["email"])
    assert asked_1[0].sha == hashlib.sha256(asked_1[0].prompt.encode("utf-8")).hexdigest()
    assert asked_1[0].prompt.startswith(raw_template.split("{{first}}")[0])

    real_lines = private_talk._lines
    line_calls = 0

    def counted_lines(t: list[dict[str, Any]]) -> list[tuple[int, int, str]]:
        nonlocal line_calls
        line_calls += 1
        return real_lines(t)

    monkeypatch.setattr(private_talk, "_lines", counted_lines)
    monkeypatch.setattr(private_talk, "get_pool", lambda *a, **k: _Pool())
    monkeypatch.setattr(private_talk, "stage_model", lambda *_a: "test-model")
    monkeypatch.setattr(private_talk, "stage_chat", fake_chat)
    monkeypatch.setattr(private_talk, "MONTHLY_USD", 30.0)

    res = drop_private(None, turns, "email")
    assert res is not None and res.lines == 1
    assert line_calls == 1
    assert len(inserts) == 2  # the lines in one batch, then the whole conversation
    assert "unnest(" in inserts[0][0]
    assert len(inserts[0][1][0]) == 2  # 2 questions in 1 batch INSERT

    line_calls = 0
    inserts.clear()
    report = private_talk.check_stored(
        private_talk.get_settings(),
        {"max_usd": 1, "limit": 1},
        lambda _c, _o, _k: turns,
        lambda _t, _tier: (1, 0.0),
    )
    assert report["counts"]["conversations"] == 1
    assert report["counts"]["cut_conversations"] == 1
    assert line_calls == 1
    assert len(inserts) == 2  # the lines in one batch, then the whole conversation
    assert "unnest(" in inserts[0][0]
    assert len(inserts[0][1][0]) == 2


def test_capped_commits_password_cuts_and_cut_race_requeues(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import contextmanager
    from types import SimpleNamespace

    commits = 0
    rollbacks = 0
    requeued: list[tuple[str, dict[str, Any]]] = []

    class _Conn:
        def commit(self) -> None:
            nonlocal commits
            commits += 1

        def rollback(self) -> None:
            nonlocal rollbacks
            rollbacks += 1

        def execute(self, sql: str, _params: Any = None) -> Any:
            if "FROM cmap.intake_thread" in sql:
                if "SELECT origin, thread_key" in sql:
                    return SimpleNamespace(fetchone=lambda: ("teams_chat", "k1", "t", None))
                return SimpleNamespace(fetchone=lambda: ("kept", None))
            if "FROM cmap.source WHERE sha256" in sql:
                return SimpleNamespace(fetchone=lambda: None)
            return SimpleNamespace(fetchone=lambda: (False,))

    class _Pool:
        @contextmanager
        def connection(self):
            yield _Conn()

    row = {
        "id": "m1",
        "author_ref": "a",
        "sent_at": T0,
        "body_text": "PO 4471 ships.",
        "raw": {},
        "drop_reason": None,
        "collected_at": T0,
        "files": None,
    }
    monkeypatch.setattr(ingest, "get_pool", lambda *a, **k: _Pool())
    monkeypatch.setattr(ingest, "_items", lambda *_a: [dict(row)])
    monkeypatch.setattr(ingest, "applies", lambda *_a: False)
    monkeypatch.setattr(ingest, "_must_check", lambda *_a: False)
    monkeypatch.setattr(
        ingest, "strip_passwords", lambda *_a, **_k: ingest.Removed(0, False)
    )
    outcome, _ = ingest.ingest_thread(
        None, "teams_chat", "k1", "t", T0, can_afford=lambda _n: False
    )
    assert outcome == "capped"
    assert commits == 1 and rollbacks == 0

    monkeypatch.setattr(ingest, "_cut_one_pooled", lambda one, _now: "waiting" if one == "t1" else "versioned")
    monkeypatch.setattr(ingest, "money_stop", lambda: None)
    monkeypatch.setattr(
        ingest, "insert_job", lambda _conn, kind, payload: requeued.append((kind, payload))
    )
    report = {"cut_threads": ["t1", "t2"]}
    monkeypatch.setattr(
        _Conn, "execute", lambda *_a: SimpleNamespace(fetchone=lambda: (report,))
    )
    ingest.handle_cut_private_messages({"id": "j1", "payload": {"from_job": "c1"}})
    again = {"from_job": "c1", "again": ["t1"]}
    assert requeued == [(ingest.CUT_KIND, again)]  # still a cut, so the check stays forced
    ingest.handle_cut_private_messages({"id": "j2", "payload": again})
    assert len(requeued) == 1
    monkeypatch.setattr(ingest, "money_stop", lambda: "spent")
    ingest.handle_cut_private_messages({"id": "j3", "payload": {"from_job": "c1"}})
    assert len(requeued) == 1
