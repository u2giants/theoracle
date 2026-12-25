"""Passwords sent without a label never reach storage. Every value here is invented."""

from __future__ import annotations

import json
import re
from typing import Any
from uuid import uuid4

import pytest

from brain.intake import graph_chats, graph_mail, ingest, passwords
from brain.intake.mail_copies import same_text
from brain.intake.passwords import PASSWORD_REMOVED, PasswordCheckError, strip_passwords
from tests.test_intake_graph_chats import PERSON_A, SINCE, human, make_client
from tests.test_intake_screen import T0, mail

PW = "Kite" + "!2041x"
CODE = "4482" + "10"


@pytest.fixture()
def asked(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A model that knows the invented secrets; the questions it was sent."""
    questions: list[str] = []

    def chat(_stage: str, messages: list[dict[str, Any]], *_a: Any, **_k: Any) -> dict[str, Any]:
        data = messages[0]["content"].split("<<<\n")[1]
        questions.append(data)
        found = [
            {"line": int(n), "value": value}
            for n, line in re.findall(r"^\[(\d+)\] (.*)$", data, re.M)
            for value in (PW, CODE, "sunflower")
            if value in line
        ]
        return {"choices": [{"message": {"content": json.dumps({"secrets": found})}}]}

    passwords._ask.cache_clear()
    monkeypatch.setattr(passwords, "stage_model", lambda *_a: "test-model")
    monkeypatch.setattr(passwords, "stage_chat", chat)
    return questions


def _rows(*texts: str) -> list[dict[str, Any]]:
    return [{"body_text": text, "raw": {}} for text in texts]


def test_a_value_sent_alone_goes_and_the_rest_stays(asked: list[str]) -> None:
    rows = _rows("What is the password for the NAS?", PW, "Thanks, PO 4471 ships", f"({PW})")
    assert strip_passwords(rows) == (1, False)
    assert [r["body_text"] for r in rows] == [
        "What is the password for the NAS?",
        PASSWORD_REMOVED,
        "Thanks, PO 4471 ships",
        f"({PASSWORD_REMOVED})",
    ]


@pytest.mark.parametrize(
    "texts",
    [
        ("Did you get the code?", CODE),
        ("Did you get the code?", f"{CODE} thanks"),
        ("验证码", CODE),
        ("La contraseña nueva", PW),
        (f"art / pass {PW}",),
        (f"no word near it {PW}",),
    ],
)
def test_the_word_check_sends_it(asked: list[str], texts: tuple[str, ...]) -> None:
    rows = _rows(*texts)
    assert strip_passwords(rows) == (1, False)
    assert PW not in repr(rows) and CODE not in repr(rows)


def test_ordinary_messages_cost_nothing(asked: list[str]) -> None:
    rows = _rows("Item code ABC48-1234 is $4.50/set", "PO#4471, ETA 11/14", "448210 units shipped to the other warehouse yesterday")
    assert strip_passwords(rows) == (0, False)
    assert asked == []


def test_a_plain_word_goes_only_from_its_own_message(asked: list[str]) -> None:
    rows = _rows("The wifi password is sunflower", *["ok"] * 20, "Ship the sunflower canvas")
    strip_passwords(rows)
    assert rows[0]["body_text"] == f"The wifi password is {PASSWORD_REMOVED}"
    assert rows[-1]["body_text"] == "Ship the sunflower canvas"


def test_every_field_of_a_provider_message_is_cleaned(asked: list[str]) -> None:
    split = PW[:4] + "<b>" + PW[4:] + "</b>"
    message = {
        "subject": "your login",
        "bodyPreview": f"use {PW}",
        "body": {"contentType": "html", "content": f"<p>use {split}</p><p>Thanks</p>"},
    }
    strip_passwords([message])
    assert PW not in repr(message) and PW[4:] not in repr(message)
    assert "Thanks" in message["body"]["content"]  # type: ignore[index]


def test_no_answer_raises_and_an_unusable_one_loses_the_suspects(
    asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise PasswordCheckError("no route")

    monkeypatch.setattr(passwords, "stage_chat", down)
    with pytest.raises(PasswordCheckError):
        strip_passwords(_rows("password", PW))
    monkeypatch.setattr(
        passwords, "stage_chat", lambda *_a, **_k: {"choices": [{"message": {"content": "no"}}]}
    )
    rows = _rows("password", PW, "thanks", "PO 4471 ships 11/14")
    assert strip_passwords(rows) == (1, True)
    assert [r["body_text"] for r in rows] == [
        "password", PASSWORD_REMOVED, "thanks", "PO 4471 ships 11/14",
    ]


def test_chat_collection_hands_on_no_password(asked: list[str]) -> None:
    chat = {
        "id": "c1",
        "topic": None,
        "lastMessagePreview": {"createdDateTime": "2026-11-11T09:05:00Z"},
    }
    page = {
        "value": [
            human("m2", "2026-11-11T09:05:00Z", CODE),
            human("m1", "2026-11-11T09:00:00Z", "can you send me the code"),
        ]
    }
    routes = {
        f"/v1.0/users/{PERSON_A}/chats": [{"value": [chat]}],
        "/v1.0/chats/c1/messages": [page],
    }
    for _ in range(2):  # the same window is collected again on the next run
        client = make_client(routes, forbidden=set(), record=[])
        (thread,) = graph_chats.collect(client, [(PERSON_A, "A")], SINCE, graph_chats.Stats())
        assert [i.body_text for i in thread.items] == [
            "can you send me the code & more",
            f"{PASSWORD_REMOVED} & more",
        ]
        assert CODE not in repr(thread)
    assert len(asked) == 1


def test_mail_collection_hands_on_no_password(
    asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    messages = [mail("m1", f"Your new login\n{PW}\nSee you Friday")]
    monkeypatch.setattr(graph_mail, "mailbox_messages", lambda *_a, **_k: iter(messages))
    stats = graph_mail.Stats()
    client: Any = None
    (thread,) = graph_mail.collect(client, [("a@example.test", "a")], T0, stats)
    assert thread.items[0].body_text == f"Your new login\n{PASSWORD_REMOVED}\nSee you Friday"
    assert PW not in repr(stats.copies)


def test_a_copy_without_the_password_is_still_the_same_mail() -> None:
    kept, cut = f"login\n{PW}\nThanks", f"login\n{PASSWORD_REMOVED}\nThanks"
    assert same_text(kept, cut) and same_text(cut, kept)
    assert not same_text(kept, f"login\n{PASSWORD_REMOVED}\nThanks a lot")


@pytest.fixture()
def old_chat(db: Any, monkeypatch: pytest.MonkeyPatch) -> tuple[str, list[bytes]]:
    """A chat stored before the check, and the thread files written from it."""
    key = f"synthetic-{uuid4()}"
    saved: list[bytes] = []

    class Store:
        def upload(self, _path: str, data: bytes, _type: str) -> None:
            saved.append(data)

    monkeypatch.setattr(ingest.storage_mod, "get_storage", Store)
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, title, verdict) "
        "VALUES ('teams_chat', %s, 't', 'kept')",
        (key,),
    )
    for n, text in enumerate(("what is the mailbox password", PW, "it works, thanks")):
        db.execute(
            "INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at, body_text, "
            "raw, content_hash) VALUES ('teams_chat', %s, %s, %s, %s, '{}', 'h')",
            (f"{key}-{n}", key, T0, text),
        )
    return key, saved


def _stored(db: Any, key: str) -> list[str]:
    rows = db.execute(
        "SELECT body_text FROM cmap.intake_item WHERE thread_key = %s ORDER BY external_id", (key,)
    ).fetchall()
    return [row[0] for row in rows]


def test_a_guess_is_never_saved_over_the_stored_message(
    db: Any,
    asked: list[str],
    old_chat: tuple[str, list[bytes]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key, saved = old_chat
    monkeypatch.setattr(
        passwords, "stage_chat", lambda *_a, **_k: {"choices": [{"message": {"content": "no"}}]}
    )
    assert ingest.ingest_thread(db, "teams_chat", key, "t", T0)[0] == "created"
    assert PW.encode() not in saved[0]
    assert _stored(db, key)[1] == PW
    db.rollback()


def test_rereading_an_old_chat_does_not_bring_it_back(
    db: Any,
    asked: list[str],
    old_chat: tuple[str, list[bytes]],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    key, saved = old_chat
    caplog.set_level("INFO")
    assert ingest.ingest_thread(db, "teams_chat", key, "t", T0)[0] == "created"
    assert PW.encode() not in saved[0] and b"it works, thanks" in saved[0]
    assert len(asked) == 1  # answered before the lock, reused under it
    assert _stored(db, key)[1] == PASSWORD_REMOVED
    assert "saved with 1 cut(s)" in caplog.text and PW not in caplog.text

    # The model misses it next time: the same version stands.
    passwords._ask.cache_clear()
    monkeypatch.setattr(passwords, "stage_chat", _finds_nothing)
    assert ingest.ingest_thread(db, "teams_chat", key, "t", T0)[0] == "unchanged"
    db.rollback()


def _finds_nothing(*_a: Any, **_k: Any) -> dict[str, Any]:
    return {"choices": [{"message": {"content": '{"secrets": []}'}}]}


def test_an_unchanged_chat_collected_again_does_not_change(db: Any) -> None:
    key = f"synthetic-{uuid4()}"

    def collect(text: str, etag: str) -> tuple[Any, ...]:
        item = graph_chats.Item(key, key, None, T0, text, {"etag": etag, "text": text}, text)
        graph_chats.store(db, [graph_chats.Thread(key, "t", [item])])
        return db.execute(
            "SELECT body_text, raw->>'text', content_hash FROM cmap.intake_item "
            "WHERE external_id = %s",
            (key,),
        ).fetchone()

    try:
        cut = f"use {PASSWORD_REMOVED}"
        assert collect(cut, "1") == (cut,) * 3
        assert collect(f"use {PW}", "1") == (cut,) * 3  # missed this time
        assert collect("edited", "2") == ("edited",) * 3
    finally:
        db.execute("DELETE FROM cmap.intake_item WHERE thread_key = %s", (key,))
        db.execute("DELETE FROM cmap.intake_thread WHERE thread_key = %s", (key,))
        db.commit()
