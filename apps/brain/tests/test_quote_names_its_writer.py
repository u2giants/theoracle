"""A quote carries its writer's name or no name (#2764). Synthetic text."""

from __future__ import annotations

from typing import Any

import pytest
from psycopg.types.json import Json
from test_flat import _seed_text

from brain.answer.answer import _finalize_citations
from brain.read.transcript import Turn, pack_turns
from brain.read.writer import certain_locator, certain_locators

AT = "2026-09-09T10:00:00+00:00"
LOCATOR = {"turn": 4, "speaker": "Ann Lee", "t0": AT}
NAMELESS = {"turn": 4}


def _of(text: str, quote: str | None = None, before: tuple[str, ...] = ()) -> object:
    return certain_locator(LOCATOR, text, quote, before)


def test_a_plain_message_keeps_its_sender_and_time() -> None:
    text = "Ann Lee: Hi all,\nplease note that the carton is 12 x 9.\nWe ship at 3:15 on 9/12."
    assert _of(text, "the carton is 12 x 9") == LOCATOR
    assert _of(text) == LOCATOR


@pytest.mark.parametrize(
    "marker",
    [
        "From: Bo Chan <bo@example.com>",
        "**From:** Bo Chan",
        "发件人： 陈波",
        "On Tue, Sep 8, 2026 at 9:14 AM Bo Chan wrote:",
        "陈波 于2026年9月8日写道：",
        "---------- Forwarded message ----------",
        "> an older line",
        "9.9.2026 Bo: note",
        "- 9/9 Bo Chan: note",
        "Bo 9/9: note",
        "Bo Chan: next message",
        "Bo: next message",
        "bo: next message",
        "bo@example.com: next message",
        "陈波: next message",
        "bo chan: next message",
        "Bo Chan (Some Trade Company Of Many Words): next message",
        "ABC - Bo Chan (SH): next message",
        "Chan, Bo [C]: next message",
        "Bo（陈波）: next message",
        "13800000000: next message",
        "please note: it could be a name",
    ],
)
def test_words_after_somebody_elses_marker_carry_no_name(marker: str) -> None:
    text = f"Ann Lee: See below.\n{marker}\nThe carton changed."
    assert _of(text, "The carton changed.") == NAMELESS
    assert _of(text, "See below.") == LOCATOR
    # The source page shows one line above the whole passage.
    assert _of(text) == NAMELESS
    # A quote that runs over the marker holds two people's words.
    assert _of(text, text[9:]) == NAMELESS


def test_a_dated_note_right_after_the_senders_name() -> None:
    assert _of("Ann Lee: 9.9.2026 Bo: carton changed.", "carton changed.") == NAMELESS


def test_a_later_message_of_the_same_sender_keeps_the_name_not_the_time() -> None:
    text = "Ann Lee: First.\nBo Chan: Second.\nAnn Lee: The carton changed."
    assert _of(text, "The carton changed.") == {"turn": 4, "speaker": "Ann Lee"}


def test_a_quoted_mail_may_address_the_sender() -> None:
    text = "Ann Lee: See below.\nFrom: Bo Chan\nAnn Lee: please confirm.\nThe carton changed."
    assert _of(text, "The carton changed.") == NAMELESS


def test_words_said_twice_need_the_same_writer() -> None:
    text = "Ann Lee: The carton changed.\nBo Chan: The carton changed."
    assert _of(text, "The carton changed.") == NAMELESS


def test_a_forwarded_mail_goes_on_in_the_next_passage() -> None:
    text = "Ann Lee: The carton changed."
    assert _of(text, "The carton changed.") == LOCATOR
    before = ("Ann Lee: See below.\nFrom: Bo Chan\nHello.", "Ann Lee: More.")
    assert _of(text, "The carton changed.", before[:1]) == NAMELESS
    assert _of(text, "The carton changed.", before) == NAMELESS
    addressed = "Ann Lee: More details.\nAnn Lee: please confirm.\nThe carton changed."
    assert _of(addressed, "The carton changed.", before) == NAMELESS


@pytest.mark.parametrize("locator", [None, {"page": 3}, {"turn": 1}])
def test_other_places_stay_as_they_are(locator: object) -> None:
    assert certain_locator(locator, "Bo Chan: x", "x") == locator


@pytest.mark.parametrize("sender", ["Bo Chan", "bob", "ABC | Bo (Tracker+)"])
def test_packed_messages_name_only_the_first_senders_words(sender: str) -> None:
    turns = [Turn("Ann Lee", AT, "The carton is ready."), Turn(sender, AT, "It changed.")]
    [passage] = pack_turns(turns)
    assert certain_locator(passage.locator, passage.text, "The carton is ready.")["speaker"] == "Ann Lee"
    assert certain_locator(passage.locator, passage.text, "It changed.") == {"turn": 1}


def test_the_source_page_follows_a_long_message() -> None:
    first = "Ann Lee: See below.\nFrom: Bo Chan\nHello."
    rest = "Ann Lee: The carton changed."
    new = {"turn": 5, "speaker": "Ann Lee", "t0": AT}
    assert certain_locators([(LOCATOR, first), (LOCATOR, rest), (new, rest)]) == [
        NAMELESS,
        NAMELESS,
        new,
    ]


def test_deep_in_a_very_long_message_there_is_no_name() -> None:
    assert _of("Ann Lee: Hi.", "Hi.", ("Ann Lee: Plain.",) * 5) == LOCATOR
    assert _of("Ann Lee: Hi.", "Hi.", ("Ann Lee: Plain.",) * 6) == NAMELESS


def test_a_citation_and_the_source_page_leave_out_a_wrong_name(
    client: Any, admin_headers: dict[str, str], db: Any
) -> None:
    source = _seed_text(db, "unused", "thread")
    db.execute("DELETE FROM cmap.chunk WHERE source_id = %s", (source,))
    texts = (
        "Ann Lee: The first carton is ready now.\nFrom: Bo Chan\nThe second carton changed its size.",
        "Ann Lee: The third carton waits for a new label.",
    )
    ids = [
        str(
            db.execute(
                "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
                "VALUES (%s, %s, %s, %s, 9) RETURNING id",
                (source, ordinal, Json(LOCATOR), text),
            ).fetchone()[0]
        )
        for ordinal, text in enumerate(texts)
    ]
    db.commit()
    quotes = [
        (0, "The first carton is ready now."),
        (0, "The second carton changed its size."),
        (1, "The third carton waits for a new label."),
    ]
    _, citations = _finalize_citations(
        "One is ready. [1] Two changed. [2] Three waits. [3]",
        [{"chunk_id": ids[at], "quote": quote} for at, quote in quotes],
        [
            {"id": key, "source_id": source, "title": "t", "locator": LOCATOR, "text": text}
            for key, text in zip(ids, texts, strict=True)
        ],
    )
    assert [cite["locator"] for cite in citations] == [LOCATOR, NAMELESS, NAMELESS]
    page = client.get(f"/sources/{source}/chunks", headers=admin_headers).json()
    assert [chunk["locator"] for chunk in page["chunks"]] == [NAMELESS, NAMELESS]
