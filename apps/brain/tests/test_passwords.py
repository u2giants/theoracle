"""Passwords sent without a label never reach storage. Every value here is invented."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import pytest
from psycopg.types.json import Json

from brain.intake import graph_chats, graph_mail, ingest, passwords
from brain.intake.mail_copies import same_text
from brain.intake.passwords import (
    PASSWORD_REMOVED,
    PasswordCheckError,
    clean_passages,
    older_copy,
    strip_passwords,
)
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
            for value in (PW, CODE, "123-456", "sunflower")
            if value in line
        ]
        return {"choices": [{"message": {"content": json.dumps({"secrets": found})}}]}

    passwords._ask.cache_clear()
    monkeypatch.setattr(passwords, "stage_model", lambda *_a: "test-model")
    monkeypatch.setattr(passwords, "stage_chat", chat)
    return questions


def _rows(*texts: str) -> list[dict[str, Any]]:
    return [{"body_text": text, "raw": {}} for text in texts]


@pytest.mark.parametrize("configured_stage", ["ops_credential_screen", "flat"])
def test_strip_passwords_uses_the_configured_stage(
    asked: list[str], monkeypatch: pytest.MonkeyPatch, configured_stage: str,
) -> None:
    monkeypatch.setattr(
        passwords, "stage_model", lambda _settings, stage: {configured_stage: "test-model"}.get(stage)
    )
    chat = Mock(wraps=passwords.stage_chat)
    monkeypatch.setattr(passwords, "stage_chat", chat)
    rows = _rows("What is the password?", PW)

    assert strip_passwords(rows)[:2] == (1, False)
    assert rows[1]["body_text"] == PASSWORD_REMOVED
    assert chat.call_count == 1
    assert chat.call_args.args[0] == configured_stage


def test_a_value_sent_alone_goes_and_the_rest_stays(asked: list[str]) -> None:
    rows = _rows("What is the password for the NAS?", PW, "Thanks, PO 4471 ships", f"({PW})")
    assert strip_passwords(rows)[:2] == (1, False)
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
    assert strip_passwords(rows)[:2] == (1, False)
    assert PW not in repr(rows) and CODE not in repr(rows)


def test_ordinary_messages_cost_nothing(asked: list[str]) -> None:
    rows = _rows("Item code ABC48-1234 is $4.50/set", "PO#4471, ETA 11/14", "448210 units shipped to the other warehouse yesterday")
    assert strip_passwords(rows)[:2] == (0, False)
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
    assert strip_passwords(rows)[:2] == (1, True)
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


def test_a_stored_email_loses_the_value_when_its_conversation_is_put_together(
    db: Any, asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ingest.storage_mod, "get_storage", lambda: None)  # no version yet
    key = f"synthetic-{uuid4()}"
    for n, text in enumerate(("what is the login?", "one moment", "it is sunflower")):
        db.execute(
            "INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at, body_text, "
            "raw, content_hash) VALUES ('email', %s, %s, %s, %s, %s, 'h')",
            (f"{key}-{n}", key, T0, text, Json({"uniqueBody": {"content": text}, "body": {"content": text}})),
        )
    ingest._strip_stored(db, "email", key, ingest._items(db, "email", key))
    saved = db.execute(
        "SELECT body_text, raw::text, content_hash FROM cmap.intake_item WHERE external_id = %s",
        (f"{key}-2",),
    ).fetchone()
    assert saved[0] == f"it is {PASSWORD_REMOVED}" and saved[1].count(PASSWORD_REMOVED) == 2
    assert "sunflower" not in str(saved) and saved[2] != "h"
    assert _stored(db, key)[:2] == ["what is the login?", "one moment"]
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


@pytest.mark.parametrize("name", ["DB_PASSWORD", "DO_ACCESS_KEY", "MAIL_API_KEY", "JWT_SECRET", "APP_TOKEN"])
def test_a_settings_page_keeps_its_lines_without_the_value(asked: list[str], name: str) -> None:
    text = f"# ENV localhost\n{name}={PW}\nDB_NAME=postgres"
    assert clean_passages([text]) == [f"# ENV localhost\n{name}={PASSWORD_REMOVED}\nDB_NAME=postgres"]


def test_a_private_key_goes_as_a_whole_across_passages(asked: list[str]) -> None:
    start, end = (f"-----{word} RSA PRIVATE KEY-----" for word in ("BEGIN", "END"))
    assert clean_passages(
        [f"JWT\n{start}\nAAAA", "BBBB\nCCCC", f"DDDD\n{end}\nnext step", f"DDDD\n{end}\nnext step two"]
    ) == [
        f"JWT\n{PASSWORD_REMOVED}",
        PASSWORD_REMOVED,
        f"{PASSWORD_REMOVED}\nnext step",
        f"{PASSWORD_REMOVED}\nnext step two",
    ]
    whole = f"a {start} AAAA {end} b {start} BBBB {end} c"
    assert clean_passages([whole, "d"]) == [f"a {PASSWORD_REMOVED} b {PASSWORD_REMOVED} c", "d"]
    assert asked == []


def _answers(monkeypatch: pytest.MonkeyPatch, *marks: dict[str, Any]) -> None:
    reply = json.dumps({"secrets": list(marks)})
    monkeypatch.setattr(
        passwords, "stage_chat", lambda *_a, **_k: {"choices": [{"message": {"content": reply}}]}
    )


def test_a_code_does_not_break_a_date_or_an_id(
    asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _answers(monkeypatch, {"line": 0, "value": "2026"})
    message = {
        "id": "AAA-2026",
        "receivedDateTime": "2026-11-11T09:05:00Z",
        "body": {"contentType": "text", "content": "the pin is 2026"},
    }
    strip_passwords([message])
    assert message["id"] == "AAA-2026"
    assert message["receivedDateTime"] == "2026-11-11T09:05:00Z"
    assert message["body"]["content"] == f"the pin is {PASSWORD_REMOVED}"  # type: ignore[index]


def test_a_mark_on_the_wrong_line_still_counts_and_an_invented_one_does_not(
    asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _answers(monkeypatch, {"line": 0, "value": PW})
    rows = _rows("password", PW)
    assert strip_passwords(rows)[:2] == (1, False)
    assert rows[1]["body_text"] == PASSWORD_REMOVED
    passwords._ask.cache_clear()
    _answers(monkeypatch, {"line": 0, "value": "not in the text"})
    rows = _rows("password", PW)
    assert strip_passwords(rows)[:2] == (1, True)
    assert rows[1]["body_text"] == PASSWORD_REMOVED


def test_without_a_model_nothing_is_stored_unchecked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(passwords, "stage_model", lambda *_a: None)
    with pytest.raises(PasswordCheckError):
        clean_passages([f"DB_PASSWORD={PW}"])
    assert clean_passages(["PO 4471 ships"]) == ["PO 4471 ships"]


@pytest.mark.parametrize("item_type", ["doc_page", None])
def test_a_clickup_source_is_read_without_the_password(
    db: Any, storage: Any, asked: list[str], monkeypatch: pytest.MonkeyPatch, item_type: str | None
) -> None:
    from brain.read import pipeline

    monkeypatch.setattr(pipeline, "embed_and_store", lambda *_a, **_k: None)
    monkeypatch.setattr(pipeline, "business_of_page", lambda _c, texts: dict(enumerate(texts)))
    monkeypatch.setattr(pipeline.function_assign_mod, "assign_sources_functions", lambda *_a, **_k: None)
    path = f"test/{uuid4()}.txt"
    storage.upload(path, f"Setup\nDB_PASSWORD={PW}\nDB_NAME=postgres".encode(), "text/plain")
    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, original_filename, storage_path, sha256, bytes, "
        "origin, provider_item_type) VALUES ('text', 'Setup', 'setup.txt', %s, %s, 40, 'clickup', %s) "
        "RETURNING id::text",
        (path, path, item_type),
    ).fetchone()[0]
    db.commit()
    pipeline.handle_read_source({"payload": {"source_id": source_id}})
    texts = " ".join(
        r[0]
        for r in db.execute("SELECT text FROM cmap.chunk WHERE source_id = %s", (source_id,)).fetchall()
    )
    assert PW not in texts
    assert f"DB_PASSWORD={PASSWORD_REMOVED}" in texts and "DB_NAME=postgres" in texts


@pytest.mark.parametrize("reassembled", [False, True])
def test_a_password_in_a_clickup_conversation_does_not_come_back(
    db: Any, storage: Any, asked: list[str], monkeypatch: pytest.MonkeyPatch, reassembled: bool
) -> None:
    from brain.read import pipeline

    monkeypatch.setattr(pipeline, "embed_and_store", lambda *_a, **_k: None)
    monkeypatch.setattr(pipeline.function_assign_mod, "assign_sources_functions", lambda *_a, **_k: None)
    path = f"cmap/{uuid4()}/thread.json"
    said = [("Kim", f"The password is {PW} for the portal"), ("Lee", "PO 4471 ships")]
    messages = [
        {"speaker": who, "text": text, "timestamp": "2026-12-01T10:00:00+00:00"} for who, text in said
    ]
    messages.append({"speaker": "Lee", "timestamp": "2026-12-01T10:05:00+00:00"})  # without a text
    # The form a conversation gets after one of its messages was deleted.
    whole = {"reassembled_from": str(uuid4()), "turns": messages} if reassembled else messages
    storage.upload(path, json.dumps(whole).encode(), "application/json")
    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, original_filename, storage_path, sha256, bytes, origin) "
        "VALUES ('transcript', 'Task', 'thread.json', %s, %s, 40, 'clickup') RETURNING id::text",
        (path, path),
    ).fetchone()[0]
    db.commit()
    clean = f"Kim: The password is {PASSWORD_REMOVED} for the portal\nLee: PO 4471 ships"

    def read() -> list[tuple[str]]:
        pipeline.handle_read_source({"payload": {"source_id": source_id}})
        return db.execute("SELECT text FROM cmap.chunk WHERE source_id = %s", (source_id,)).fetchall()

    assert read() == [(clean,)]
    stored = json.loads(storage.download(path))
    assert PW not in str(stored)
    if reassembled:
        assert stored["reassembled_from"] == whole["reassembled_from"]
        stored = stored["turns"]
    assert stored[1:] == messages[1:]
    assert db.execute(
        "SELECT messages IS NOT NULL FROM cmap.conversation_messages WHERE source_id = %s", (source_id,)
    ).fetchone() == (True,)
    # Once more, with a check that finds nothing any more.
    monkeypatch.setattr(pipeline, "clean_passages", lambda texts: texts)
    assert read() == [(clean,)]


def test_an_answer_is_kept_as_a_place_and_not_asked_twice(db: Any, asked: list[str]) -> None:
    texts = (f"password for {uuid4()}", PW, "the wifi password", "sunflower")
    first, second = _rows(*texts), _rows(*texts)
    assert strip_passwords(first, db)[:2] == (2, False)
    passwords._ask.cache_clear()
    assert strip_passwords(second, db)[:2] == (2, False)
    assert first == second and len(asked) == 1
    kept = db.execute("SELECT marks FROM cmap.private_check WHERE rule = 'password'").fetchall()
    assert ([[1, 0, len(PW)], [3, 0, len("sunflower")]],) in kept
    assert PW not in str(kept) and "sunflower" not in str(kept)
    db.rollback()


def test_an_older_copy_loses_the_same_secrets(asked: list[str]) -> None:
    rows = _rows("What is the password?", PW, "and for the wifi password", "sunflower")
    clean = older_copy(strip_passwords(rows))
    copy = {"text": f"Kim: {PW}\nKim: sunflower\nKim: Ship the sunflower", "n": [1, PW]}
    assert clean(copy) == {
        "text": f"Kim: {PASSWORD_REMOVED}\nKim: {PASSWORD_REMOVED}\nKim: Ship the sunflower",
        "n": [1, PASSWORD_REMOVED],
    }


def test_other_words_do_not_pass_for_a_removed_password() -> None:
    assert same_text(f"use {PASSWORD_REMOVED} today", f"use {PW} today")
    assert not same_text(f"use {PASSWORD_REMOVED} today", "use the old door today")


def test_a_code_like_a_year_goes_only_from_its_own_message(
    asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    _answers(monkeypatch, {"line": 1, "value": "2026"})
    texts = ("What is the door code?", "2026", *["ok"] * 20, "The Spring 2026 line has 2026 units")
    rows = _rows(*texts)
    clean = older_copy(strip_passwords(rows))
    assert rows[1]["body_text"] == PASSWORD_REMOVED
    assert rows[-1]["body_text"] == texts[-1]
    copy = "\n".join(f"Kim: {text}" for text in texts)
    assert clean(copy) == copy.replace("Kim: 2026\n", f"Kim: {PASSWORD_REMOVED}\n")


def test_api_keys_in_a_sentence_are_asked_about(asked: list[str]) -> None:
    text = f"API keys in the code: the system key ({PW} for the ERP) must be changed"
    assert clean_passages([text]) == [text.replace(PW, PASSWORD_REMOVED)]


def test_a_long_token_goes_and_a_long_sentence_stays(
    asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "ab1." * 100 + "z"
    _answers(monkeypatch, {"line": 0, "value": token})
    assert clean_passages([f"access token {token} end"]) == [f"access token {PASSWORD_REMOVED} end"]
    passwords._ask.cache_clear()
    sentence = "the password was sent " + "to them again " * 20 + "today"
    _answers(monkeypatch, {"line": 0, "value": sentence})
    assert clean_passages([sentence]) == [sentence]


def test_old_empty_answer_is_refreshed_for_a_long_token(
    asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    token = "a" * (passwords.MAX_CHARS + 1)
    line = f"access token {token}"
    old_key = hashlib.sha256(passwords._prompt((line,)).encode()).hexdigest()
    db = Mock()
    db.execute.side_effect = lambda _sql, params: Mock(
        fetchall=lambda: [(old_key, [])] if old_key in params[0] else []
    )
    _answers(monkeypatch, {"line": 0, "value": token})
    rows = _rows(line)
    assert strip_passwords(rows, db)[:2] == (1, False)
    assert rows[0]["body_text"] == f"access token {PASSWORD_REMOVED}"
    assert old_key not in db.execute.call_args.args[1][0]


@pytest.mark.parametrize("label", ["Password: ", "the wifi password is ", "密码："])
def test_without_an_answer_a_labelled_word_goes_too(
    monkeypatch: pytest.MonkeyPatch, label: str
) -> None:
    passwords._ask.cache_clear()
    monkeypatch.setattr(passwords, "stage_model", lambda *_a: "test-model")
    monkeypatch.setattr(
        passwords, "stage_chat", lambda *_a, **_k: {"choices": [{"message": {"content": "?"}}]}
    )
    discussion = "The password is incorrect."
    assert clean_passages([discussion, f"{label}tulip-garden", f"{label}rose garden"]) == [
        discussion, f"{label}{PASSWORD_REMOVED}", f"{label}{PASSWORD_REMOVED}",
    ]


def test_unusable_reply_removes_wifi_password(asked: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(passwords, "stage_chat", lambda *_a, **_k: {"choices": [{"message": {"content": "?"}}]})
    rows = _rows("Wi-Fi: Summer2026")
    assert strip_passwords(rows)[:2] == (1, True)
    assert rows[0]["body_text"] == f"Wi-Fi: {PASSWORD_REMOVED}"


def test_code_alone_supports_a_grouped_login_code(asked: list[str]) -> None:
    rows = _rows("Your code is 123-456")
    assert strip_passwords(rows).values == 1
    assert rows[0]["body_text"] == f"Your code is {PASSWORD_REMOVED}"


ITEM, PRICE_CODE, ORDER = "QQQ2XYZQRS01", "QQ1X234-5678", "7000123"


@pytest.fixture()
def marks_codes(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model that wrongly takes every item number and price code for a secret."""

    def chat(_stage: str, messages: list[dict[str, Any]], *_a: Any, **_k: Any) -> dict[str, Any]:
        data = messages[0]["content"].split("<<<\n")[1]
        found = [
            {"line": int(n), "value": value}
            for n, line in re.findall(r"^\[(\d+)\] (.*)$", data, re.M)
            for value in (ITEM, PRICE_CODE, ORDER, PW, "SUMMER1-2026")
            if value in line
        ]
        return {"choices": [{"message": {"content": json.dumps({"secrets": found})}}]}

    passwords._ask.cache_clear()
    monkeypatch.setattr(passwords, "stage_model", lambda *_a: "test-model")
    monkeypatch.setattr(passwords, "stage_chat", chat)


def _emails(*texts: str) -> list[dict[str, Any]]:
    return [{"body_text": text, "raw": {"uniqueBody": {"content": text}}} for text in texts]


@pytest.mark.parametrize("make", [_rows, _emails])
def test_a_number_stays_when_nothing_speaks_for_a_password(marks_codes: None, make: Any) -> None:
    rows = make(
        f"These are the SKUs:\n{ITEM}", f"Your cost for {PRICE_CODE}. See {PW}", f"PO {ORDER} ships"
    )
    strip_passwords(rows)
    assert ITEM in rows[0]["body_text"] and ORDER in rows[2]["body_text"]
    assert rows[1]["body_text"] == f"Your cost for {PRICE_CODE}. See {PASSWORD_REMOVED}"


@pytest.mark.parametrize(
    "texts",
    [
        (f"password: {ITEM}",),
        (f"Pass: {ITEM}",),
        (f"PW: {ITEM}",),
        (f"PIN {ORDER}",),
        (f"login {ITEM}",),
        (f"Your authentication code is {ITEM}",),
        ("contact user2@example.test", f"Your authentication code is {ITEM}"),
        (f"Wi-Fi: {ITEM}",),
        ("what is the wifi password?", f"it is {ITEM}"),
        (f"I tried {ITEM} and {PW}", *["ok"] * 9, "that is the login"),
        ("me@example.test", "", f"{ITEM} and {PW}"),
        (f"try me@example.test {ITEM}", PW),
        ("did you get the code?", f"it says {ORDER}"),
        (PW, ITEM),
    ],
)
def test_a_password_shaped_like_an_item_number_still_goes(
    marks_codes: None, texts: tuple[str, ...]
) -> None:
    rows = _rows(*texts)
    strip_passwords(rows)
    assert not any(code in str(rows) for code in (ITEM, PRICE_CODE, ORDER, PW))


def test_a_word_after_pass_goes_and_a_first_pass_costs_no_item_number(marks_codes: None) -> None:
    rows = _rows("Pass: SUMMER1-2026", f"First pass: ok, see {ITEM} and {PW}")
    strip_passwords(rows)
    assert rows[0]["body_text"] == f"Pass: {PASSWORD_REMOVED}"
    rows = _rows("First pass: ok", f"see {ITEM} and {PW}")
    strip_passwords(rows)
    assert rows[1]["body_text"] == f"see {ITEM} and {PASSWORD_REMOVED}"


def test_in_an_email_only_its_own_text_and_the_one_before_count(marks_codes: None) -> None:
    rows = _emails("Your login is ready", f"Use {ITEM} please {PW}", f"Ship {ITEM}9 {PW}", f"SKU {PRICE_CODE} {PW}")
    strip_passwords(rows)
    assert ITEM not in rows[1]["body_text"]
    assert PRICE_CODE in rows[3]["body_text"] and PW not in str(rows)


@pytest.mark.parametrize(
    ("value", "goes"),
    [("448210", True), ("44821099", True), ("448210990", False), ("QQ1-448", False), ("123-456", True)],
)
def test_short_codes_exclude_dashed_business_numbers(value: str, goes: bool) -> None:
    line = f"I received two DHL codes: {value}"
    assert passwords._goes(value, line, "", line, alone=False) is goes


@pytest.mark.parametrize(
    ("value", "goes"),
    [
        ("Garden2041x", True),
        ("(Garden2041x)", True),
        (ITEM, False),
        ("garden2041", False),
        ("Gate20x", False),
        ("12-Dec-2026", False),
        ("Garden_2041x.jpg", False),
    ],
)
def test_small_and_capital_letters_with_a_digit_look_like_a_password(value: str, goes: bool) -> None:
    line = f"Use {value} please"
    assert passwords._goes(value, line, "", line, alone=False) is goes


# Invented, and none of them looks like a password by itself.
QUIET = ("garden2041", "Kite-Garden", "sunflower", "77armchair", "GATE-20-41", "4482193375x")


@pytest.fixture()
def marks_replies(monkeypatch: pytest.MonkeyPatch) -> None:
    """A model that takes the invented passwords and the numbers below for secrets."""

    def chat(_stage: str, messages: list[dict[str, Any]], *_a: Any, **_k: Any) -> dict[str, Any]:
        data = messages[0]["content"].split("<<<\n")[1]
        found = [
            {"line": int(n), "value": value}
            for n, line in re.findall(r"^\[(\d+)\] (.*)$", data, re.M)
            for value in (*QUIET, PW, ITEM, "12-Dec-2026", "1Z" + "9" * 16)
            if value in line
        ]
        return {"choices": [{"message": {"content": json.dumps({"secrets": found})}}]}

    passwords._ask.cache_clear()
    monkeypatch.setattr(passwords, "stage_model", lambda *_a: "test-model")
    monkeypatch.setattr(passwords, "stage_chat", chat)


@pytest.mark.parametrize("value", [*QUIET, PW])
@pytest.mark.parametrize("make", [_rows, _emails])
@pytest.mark.parametrize("between", [0, 1, 2])
def test_no_reply_with_a_password_stays(
    marks_replies: None, make: Any, value: str, between: int
) -> None:
    for reply in (value, f"try {value} please"):
        rows = make("what is the login for the portal?", *["ok"] * between, reply)
        strip_passwords(rows)
        assert value not in str(rows)


def test_a_known_number_far_from_the_login_question_stays_in_an_email(marks_replies: None) -> None:
    known = (ITEM, "12-Dec-2026", "1Z" + "9" * 16)
    rows = _emails("what is the login?", "ok", *[f"see {value} and {PW}" for value in known])
    strip_passwords(rows)
    assert all(value in str(rows) for value in known) and PW not in str(rows)


def test_an_email_that_is_only_a_value_loses_it_without_a_question(marks_replies: None) -> None:
    values = [value for value in QUIET if value != "sunflower"]
    for make in (_emails, _rows):
        rows = make("what do I use for the portal?", *["ok"] * 20, *values)
        strip_passwords(rows)
        assert not any(value in str(rows) for value in values)


@pytest.mark.parametrize("value", [*QUIET, PW])
def test_a_new_message_loses_every_marked_value_of_no_known_kind(
    marks_replies: None, value: str
) -> None:
    # Checked before its conversation is there: the question may stand in an earlier message.
    text = f"try {value} please, or {PW}, for {ITEM}"
    for message in (
        {"uniqueBody": {"content": text}, "body": {"content": text}},
        {"body": {"content": text}},
    ):
        strip_passwords([message])
        assert value not in str(message) and PW not in str(message) and ITEM in str(message)


def test_a_word_or_an_item_number_sent_alone_costs_no_question(asked: list[str]) -> None:
    strip_passwords(_rows("Thanks", ITEM, "7000123", "https://example.test/a1", "$12.50", "ok-ok"))
    assert not asked


def test_a_picture_inside_an_email_costs_no_question(asked: list[str]) -> None:
    rows = _rows(f"These are the SKUs:\n{ITEM}\n[cid:image001.png@01AB2CD3.4E5F6A70]")
    assert strip_passwords(rows)[:2] == (0, False) and not asked


def test_password_cache_does_not_retain_raw_lines(
    asked: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from contextlib import contextmanager
    from types import SimpleNamespace

    secret = "Kite" + "!2041x"
    rows = _rows("What is the NAS password?", secret, "PO 4471 ships")
    passwords._ask.cache_clear()
    assert strip_passwords(rows)[:2] == (1, False)
    assert secret not in repr(rows)
    assert passwords._ask.cache_info()[0] == 1
    assert passwords._ask.cache_info()[1] == passwords.ASK_CACHE_MAXSIZE
    cache_snapshot = dict(passwords._ask_cache._data)
    assert secret not in repr(cache_snapshot)
    for key, (offsets, guessed) in cache_snapshot.items():
        assert isinstance(key, str) and len(key) == 64 and re.fullmatch(r"[0-9a-f]{64}", key)
        assert guessed is False
        assert all(
            isinstance(item, tuple) and len(item) == 3 and all(isinstance(v, int) for v in item)
            for item in offsets
        )

    # DB-backed pooled mode must not populate the RAM cache and must batch-insert.
    passwords._ask.cache_clear()
    queries: list[tuple[str, Any]] = []
    seen_open: list[int] = []

    class _Conn:
        def commit(self) -> None:
            pass

        def execute(self, sql: str, params: Any = None) -> Any:
            queries.append((sql, params))
            return SimpleNamespace(fetchall=lambda: [])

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

    import threading

    barrier = threading.Barrier(2, timeout=5)

    def fake_chat(_stage: str, messages: list[dict[str, Any]], *_a: Any, **_k: Any) -> dict[str, Any]:
        barrier.wait()
        seen_open.append(pool.open)
        data = messages[0]["content"].split("<<<\n")[1]
        found = [
            {"line": int(n), "value": secret}
            for n, line in re.findall(r"^\[(\d+)\] (.*)$", data, re.M)
            if secret in line
        ]
        return {"choices": [{"message": {"content": json.dumps({"secrets": found})}}]}

    monkeypatch.setattr(passwords, "get_pool", lambda *a, **k: pool)
    monkeypatch.setattr(passwords, "stage_chat", fake_chat)

    multi_lines: list[str] = []
    for idx in range(5):
        multi_lines.extend([f"password block {idx}", secret, *["filler line"] * 20])
    multi = _rows(*multi_lines)
    assert strip_passwords(multi, use_pool=True)[:2] == (1, False)
    assert secret not in repr(multi)
    assert seen_open == [0, 0]
    assert pool.open == 0
    assert passwords._ask.cache_info()[0] == 0
    selects = [q for q in queries if q[0].startswith("SELECT question_sha256")]
    inserts = [q for q in queries if q[0].startswith("INSERT INTO cmap.private_check")]
    assert len(selects) == 1 and len(selects[0][1][0]) == 2
    assert len(inserts) == 1 and "unnest(" in inserts[0][0] and len(inserts[0][1][0]) == 2
