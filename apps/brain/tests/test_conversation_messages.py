"""Each message of a passage keeps its own sender and time (#3159). Synthetic text."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

import httpx
import pytest

from brain.answer.answer import _finalize_citations
from brain.function_assign import _with_speakers
from brain.intake import ingest
from brain.intake.passwords import PASSWORD_REMOVED, Removed
from brain.read import fill_messages
from brain.read.fill_messages import _follows, handle_fill_messages
from brain.read.pipeline import _store_chunks
from brain.read.transcript import Turn, read_message_thread
from brain.read.writer import (
    Messages,
    certain_locator,
    certain_locators,
    fingerprint,
    messages_of,
)
from brain.storage import StorageError

FIRST, SECOND, THIRD = (f"2026-09-0{day}T10:00:00+00:00" for day in (7, 8, 9))
READY, CHANGED = "The first carton is ready.", "The second carton changed its size."
NOBODY = (None, None)


def _file(*messages: tuple[str, str, str]) -> bytes:
    return json.dumps([{"speaker": s, "timestamp": at, "text": t} for s, at, t in messages]).encode()


def _read(*messages: tuple[str, str, str]) -> tuple[list[Any], Messages]:
    chunks, turns = read_message_thread(_file(*messages).decode())
    senders = [[t.speaker, t.t0, t.text.strip().count("\n") + 1] for t in turns]
    prints = frozenset(fingerprint(c.locator["turn"], c.text) for c in chunks)
    return chunks, Messages(senders, prints)


def _names(
    locator: Any, text: str, quote: str | None = None, messages: Any = None
) -> tuple[Any, Any]:
    found = certain_locator(locator, text, quote, messages=messages)
    return found.get("speaker"), found.get("t0")


@pytest.mark.parametrize(
    "sender",
    [
        "Bo Chan",
        "bo chan",
        "Bo Chan (Some Trade Company Of Many Words)",
        "ABC - Bo Chan (SH)",
        "ABC | Bo / Export",
        "Chan, Bo [C]",
        "Bo（陈波）",
        "13800000000",
        "bo@example.com",
    ],
)
def test_every_message_of_a_passage_has_its_own_sender_and_time(sender: str) -> None:
    [passage], messages = _read(
        ("Ann Lee", FIRST, f"Hi,\nplease note: the size.\n{READY}"),
        (sender, SECOND, f"Hello.\n{CHANGED}"),
        ("Ann Lee", THIRD, "Thanks to all."),
    )
    known = (passage.locator, passage.text)
    assert _names(*known, CHANGED, messages) == (sender, SECOND)
    assert _names(*known, "Thanks to all.", messages) == ("Ann Lee", THIRD)
    assert _names(*known, "Hi,", messages) == ("Ann Lee", FIRST)
    # Two people's words, and the whole passage, belong to nobody.
    assert _names(*known, passage.text[-60:], messages) == NOBODY
    assert _names(*known, None, messages) == NOBODY


def test_a_label_inside_a_message_no_longer_costs_the_name() -> None:
    [passage], messages = _read(("Ann Lee", FIRST, f"Hi,\nplease check this: now.\n{READY}"))
    assert _names(passage.locator, passage.text, READY) == NOBODY
    assert _names(passage.locator, passage.text, READY, messages) == ("Ann Lee", FIRST)


@pytest.mark.parametrize("marker", ["From: Cy Diaz", "9.9.2026 Cy: note", "> older", "Cy: he said"])
def test_forwarded_mail_and_dated_notes_stay_without_a_name(marker: str) -> None:
    [passage], messages = _read(
        ("Ann Lee", FIRST, f"See below.\n{marker}\n{READY}"), ("Bo Chan", SECOND, CHANGED)
    )
    known = (passage.locator, passage.text)
    assert _names(*known, READY, messages) == NOBODY
    assert _names(*known, "See below.", messages) == ("Ann Lee", FIRST)
    # The next message starts anew.
    assert _names(*known, CHANGED, messages) == ("Bo Chan", SECOND)


def test_a_sender_without_a_name_is_nobody() -> None:
    [passage], messages = _read(("Unknown", FIRST, READY), ("Bo Chan", SECOND, CHANGED))
    known = (passage.locator, passage.text)
    # The time of the message is still certain.
    assert _names(*known, READY, messages) == _names(*known, READY) == (None, FIRST)
    assert _names(*known, CHANGED, messages) == ("Bo Chan", SECOND)


def test_a_passage_changed_later_never_gets_a_shifted_name() -> None:
    [passage], messages = _read(
        ("Ann Lee", FIRST, f"One.\nTwo.\n{READY}"),
        ("bo chan", SECOND, f"Three.\n{CHANGED}"),
        ("Cy Diaz", THIRD, "Four."),
    )
    assert _names(passage.locator, passage.text, CHANGED, messages) == ("bo chan", SECOND)
    # Private lines cut, a line added, a password blanked without moving a line.
    for changed in (
        passage.text.replace("One.\n", ""),
        passage.text.replace("One.", "One.\nMore."),
        passage.text.replace("Two.", PASSWORD_REMOVED),
    ):
        for quote in (READY, CHANGED, "Four."):
            assert _names(passage.locator, changed, quote, messages) == _names(
                passage.locator, changed, quote
            )
        assert _names(passage.locator, changed, CHANGED, messages) == NOBODY
    # The same words at another place are another passage.
    assert _names({**passage.locator, "turn": 2}, passage.text, CHANGED, messages) == NOBODY


def test_a_count_that_does_not_fit_gives_the_careful_rule() -> None:
    [passage], messages = _read(("Ann Lee", FIRST, f"One.\n{READY}"), ("Bo Chan", SECOND, CHANGED))
    short = messages._replace(senders=[["Ann Lee", FIRST, 1], ["Bo Chan", SECOND, 1]])
    known = (passage.locator, passage.text)
    for quote in (READY, CHANGED, None):
        assert _names(*known, quote, short) == _names(*known, quote)


def test_a_break_in_a_senders_name_moves_nobody(db: Any, storage: Any) -> None:
    data = _file(("Ann\nLee", FIRST, READY), ("Bo Chan", SECOND, CHANGED), ("Cy Diaz", THIRD, "Ok."))
    source = _source(db, storage, data)
    chunks, turns = read_message_thread(data.decode())
    _store_chunks(source, chunks, turns)
    messages = messages_of(db, [source])[source]
    known = (chunks[0].locator, chunks[0].text)
    assert _names(*known, CHANGED, messages) == ("Bo Chan", SECOND)
    assert _names(*known, "Ok.", messages) == ("Cy Diaz", THIRD)


def test_a_long_message_goes_on_in_its_next_passages() -> None:
    long = " ".join(f"Carton {n} is packed and ready to go." for n in range(120))
    chunks, messages = _read(
        ("Ann Lee", FIRST, long),
        ("Bo Chan", SECOND, f"{long}\nFrom: Cy Diaz\n{long}"),
        ("Ann Lee", THIRD, "Thanks to all."),
    )
    names = [
        (item.get("speaker"), item.get("t0"))
        for item in certain_locators([(c.locator, c.text) for c in chunks], messages)
    ]
    assert names[0] == names[1] == ("Ann Lee", FIRST)
    assert ("Bo Chan", SECOND) in names
    assert names[-2:] == [NOBODY, ("Ann Lee", THIRD)]


def _path(db: Any, source: str) -> str:
    row = db.execute("SELECT storage_path FROM cmap.source WHERE id = %s", (source,)).fetchone()
    return str(row[0])


def _source(db: Any, storage: Any, data: bytes) -> str:
    source = str(
        db.execute(
            "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, origin) VALUES "
            "('transcript', 't', 'cmap/' || gen_random_uuid() || '/thread.json', "
            "md5(random()::text), 1, 'clickup') RETURNING id"
        ).fetchone()[0]
    )
    storage.upload(_path(db, source), data, "application/json")
    db.commit()
    return source


def _stored(db: Any, storage: Any) -> tuple[str, str, Any]:
    """A read conversation of two senders: its id, its passage's id, the passage."""
    data = _file(("Ann Lee", FIRST, READY), ("bo chan", SECOND, CHANGED))
    source = _source(db, storage, data)
    chunks, turns = read_message_thread(data.decode())
    [(chunk_id, _)] = _store_chunks(source, chunks, turns)
    return source, chunk_id, chunks[0]


def _cited(chunk_id: str, source: str, passage: Any, employee: str | None = None) -> Any:
    shown = {"id": chunk_id, "source_id": source, "title": "t"}
    _, [cite] = _finalize_citations(
        "Two changed. [1]",
        [{"chunk_id": chunk_id, "quote": CHANGED}],
        [{**shown, "text": passage.text, "locator": passage.locator}],
        employee_id=employee,
    )
    return cite["locator"]


def _rows(db: Any) -> dict[str, Any]:
    db.commit()
    rows = db.execute("SELECT source_id, messages FROM cmap.conversation_messages").fetchall()
    return {str(row[0]): row[1] for row in rows}


def test_a_reading_stores_them_and_every_place_shows_them(
    client: Any, admin_headers: dict[str, str], db: Any, storage: Any
) -> None:
    source, chunk_id, passage = _stored(db, storage)
    assert _rows(db) == {source: [["Ann Lee", FIRST, 1], ["bo chan", SECOND, 1]]}
    assert _cited(chunk_id, source, passage) == {"turn": 1, "speaker": "bo chan", "t0": SECOND}
    # Of mail and chats the page shows no sender at all.
    db.execute("UPDATE cmap.source SET origin = NULL WHERE id = %s", (source,))
    db.commit()
    [shown] = client.get(f"/sources/{source}/chunks", headers=admin_headers).json()["chunks"]
    assert shown["locator"] == {"turn": 1}
    row = (chunk_id, passage.text, passage.locator, None, "clickup", source)
    assert _with_speakers(db, [row])[0]["speaker"] is None


def test_a_new_reading_writes_the_row_again(db: Any, storage: Any) -> None:
    source, _, passage = _stored(db, storage)
    chunks, turns = read_message_thread(_file(("Cy Diaz", THIRD, READY)).decode())
    _store_chunks(source, chunks, turns)
    assert _rows(db) == {source: [["Cy Diaz", THIRD, 1]]}
    _store_chunks(source, [passage])
    assert _rows(db) == {}


def test_a_cut_writes_the_row_again(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, chunk_id, _ = _stored(db, storage)
    monkeypatch.setattr(ingest, "thread_source_ids", lambda *_: [source])
    ingest._clean_versions(db, "email", "m", Removed(1, False, ("first", "bo chan")))
    assert _rows(db) == {source: [["Ann Lee", FIRST, 1], [PASSWORD_REMOVED, SECOND, 1]]}
    [text] = db.execute("SELECT text FROM cmap.chunk WHERE id = %s", (chunk_id,)).fetchone()
    messages = messages_of(db, [source])[source]
    locator = {"turn": 1, "speaker": "Ann Lee", "t0": FIRST}
    assert _names(locator, text, "carton is ready.", messages) == ("Ann Lee", FIRST)
    # What stands where a password was is no sender.
    assert _names(locator, text, CHANGED, messages) == (None, SECOND)


def test_senders_are_read_only_through_a_source_the_reader_may_open(
    db: Any, storage: Any
) -> None:
    source, chunk_id, passage = _stored(db, storage)
    reader, other = str(uuid4()), str(uuid4())
    named = {"turn": 1, "speaker": "bo chan", "t0": SECOND}
    assert _cited(chunk_id, source, passage, other) == named
    db.execute(
        "UPDATE cmap.source SET visibility_scope = 'restricted', allowed_employee_ids = %s::uuid[] "
        "WHERE id = %s",
        ([reader], source),
    )
    db.commit()
    assert _cited(chunk_id, source, passage, reader) == named
    assert _cited(chunk_id, source, passage, other) == {"turn": 1}
    assert not messages_of(db, [source])
    for closed in (
        "visibility_scope = 'quarantined', allowed_employee_ids = '{}'",
        "visibility_scope = 'workspace', retracted_at = now()",
    ):
        db.execute(f"UPDATE cmap.source SET {closed} WHERE id = %s", (source,))
        assert not messages_of(db, [source], reader)
    db.execute("DELETE FROM cmap.source WHERE id = %s", (source,))
    assert _rows(db) == {}


def test_old_conversations_are_filled_once_and_only_when_they_fit(db: Any, storage: Any) -> None:
    data = _file(("Ann Lee", FIRST, READY), ("Bo Chan", SECOND, CHANGED))
    chunks, _ = read_message_thread(data.decode())
    other, _ = read_message_thread(_file(("Ann Lee", FIRST, "Something else.")).decode())
    good, changed, gone, empty = (_source(db, storage, data) for _ in range(4))
    _store_chunks(good, chunks)
    _store_chunks(gone, chunks)
    _store_chunks(changed, other)
    storage.objects.pop(_path(db, gone))
    passages = "SELECT id, locator, xmin::text FROM cmap.chunk ORDER BY id"
    before = db.execute(passages).fetchall()

    handle_fill_messages({"id": None, "payload": {"limit": 1}})
    assert len(_rows(db)) == 1
    handle_fill_messages({"id": None, "payload": {}})
    rows = _rows(db)
    assert empty not in rows
    assert rows == {
        good: [["Ann Lee", FIRST, 1], ["Bo Chan", SECOND, 1]],
        changed: None,
        gone: None,
    }
    assert db.execute(passages).fetchall() == before  # no passage was written
    storage.objects.clear()
    handle_fill_messages({"id": None, "payload": {}})
    assert _rows(db) == rows


LOST = [httpx.ReadError("cut"), httpx.ReadTimeout("slow"), StorageError("busy", 503)]


def _faulty(
    storage: Any, monkeypatch: pytest.MonkeyPatch, path: str, faults: list[Exception]
) -> None:
    """The next downloads of ``path`` end with ``faults``; nothing really waits."""
    whole = storage.download

    def download(key: str) -> bytes:
        if key == path and faults:
            raise faults.pop(0)
        return whole(key)

    monkeypatch.setattr(storage, "download", download)
    monkeypatch.setattr(fill_messages, "WAITS", (0, 0, 0))


def _forget(db: Any) -> None:
    db.execute("DELETE FROM cmap.conversation_messages")
    db.commit()


def test_a_passing_fault_is_tried_again_in_the_same_run(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, *_ = _stored(db, storage)
    rows = _rows(db)
    _forget(db)
    _faulty(storage, monkeypatch, _path(db, source), [*LOST])
    handle_fill_messages({"id": None, "payload": {}})
    assert _rows(db) == rows
    assert rows[source]


def test_a_fault_that_stays_leaves_the_conversation_for_a_later_run(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    lost, good = (_stored(db, storage)[0] for _ in range(2))
    rows = _rows(db)
    _forget(db)
    _faulty(storage, monkeypatch, _path(db, lost), [*LOST, StorageError("no address")])
    handle_fill_messages({"id": None, "payload": {}})
    assert _rows(db) == {good: rows[good]}
    handle_fill_messages({"id": None, "payload": {}})
    assert _rows(db) == rows


def test_a_storage_that_gives_nothing_stops_the_run(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, *_ = _stored(db, storage)
    _forget(db)
    monkeypatch.setattr(fill_messages, "AT_ONCE", 1)
    _faulty(storage, monkeypatch, _path(db, source), [*LOST, *LOST])
    with pytest.raises(StorageError):
        handle_fill_messages({"id": None, "payload": {}})
    assert _rows(db) == {}


def test_passages_follow_only_from_their_own_messages() -> None:
    long = " ".join(f"Carton {n} is packed and ready to go." for n in range(120))
    chunks, turns = read_message_thread(
        _file(("Ann Lee", FIRST, "Hi."), ("Bo", SECOND, long), ("Ann Lee", THIRD, "Ok.")).decode()
    )
    passages = [(c.locator["turn"], c.text) for c in chunks]
    assert _follows(passages, turns)
    assert not _follows([], turns)
    assert not _follows(passages[1:], turns)
    assert not _follows([*passages[:-1], (3, "Ann Lee: No.")], turns)
    assert not _follows(passages, [Turn("Al", FIRST, "Hi."), *turns[1:]])
    assert not _follows([(None, "Ann Lee: Hi.")], turns)
