"""A number taken for a password comes back from the mailbox; a password does not."""

from __future__ import annotations

from typing import Any

import pytest

from brain.intake import ingest, numbers_back
from brain.intake.passwords import PASSWORD_REMOVED, Removed
from tests.test_held_copies import _copy, _run, _saved
from tests.test_held_copies import boxes as boxes
from tests.test_held_copies import privacy_checks as privacy_checks
from tests.test_intake_screen import T0

CUT = f"{PASSWORD_REMOVED} <https://t1.co/z>"
WHOLE = "QQQ2XYZQRS01 <https://t1.co/z>"  # what the mailbox answers


def _cut(db: Any, name: str, box: str, text: str = CUT) -> str:
    item = _copy(db, name, box, text, f"{text} history")
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
        "VALUES ('email', %s, 'kept', 1)",
        (name,),
    )
    db.commit()
    return item


def _text(db: Any, item: str) -> str:
    row = db.execute("SELECT body_text FROM cmap.intake_item WHERE id = %s", (item,)).fetchone()
    db.commit()
    return row[0]


def test_only_the_named_email_gets_its_number_back(db: Any, boxes: dict[str, Any]) -> None:
    item, other = _cut(db, "one", "number"), _cut(db, "two", "number")
    ingest.ingest_thread(db, "email", "one", "t", T0)
    db.commit()
    _run(mode="numbers_back", ids=[item])
    assert _saved(db, "numbers_back")["would_put_back"] == [item] and _text(db, item) == CUT
    _run(mode="numbers_back", ids=[item], act=True)
    assert _saved(db, "numbers_back")["put_back"] == [item]
    assert _text(db, item) == WHOLE and _text(db, other) == CUT
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'intake_ingest' "
        "AND payload->>'thread_prefix' = 'one' AND state = 'queued'"
    ).fetchone() == (1,)
    assert ingest.ingest_thread(db, "email", "one", "t", T0)[0] == "versioned"
    db.commit()


@pytest.mark.parametrize(
    ("box", "text", "why"),
    [
        ("words", CUT, "text:"),
        ("a", CUT, "not_a_number"),  # zebra, missed by the second password check
        ("trash", CUT, "deleted_by_someone"),
        ("gone", CUT, "unreadable"),
        ("secretly", CUT, "marked_private"),
        ("number", WHOLE, "nothing_removed"),
    ],
)
def test_any_other_difference_leaves_the_email_alone(
    db: Any, boxes: dict[str, Any], box: str, text: str, why: str
) -> None:
    item = _cut(db, "m", box, text)
    _run(mode="numbers_back", ids=[item], act=True)
    assert any(kind.startswith(why) for kind in _saved(db, "numbers_back")["held"][item])
    assert _text(db, item) == text


def test_unstored_history_is_not_imported(db: Any, boxes: dict[str, Any]) -> None:
    item = _cut(db, "m", "number")
    db.execute("UPDATE cmap.intake_item SET raw = raw - 'body' WHERE id = %s", (item,))
    db.commit()
    _run(mode="numbers_back", ids=[item], act=True)
    assert _saved(db, "numbers_back")["held"] == {item: ["history_changed"]}
    assert _text(db, item) == CUT


def test_every_restored_value_must_be_a_number() -> None:
    cut = f"Item {PASSWORD_REMOVED} and {PASSWORD_REMOVED}"
    assert numbers_back._only_numbers(cut, f"Item QQQ2XYZQRS01 and {PASSWORD_REMOVED}", "")
    assert not numbers_back._only_numbers(cut, "Item QQQ2XYZQRS01 and zebra", "")
    assert not numbers_back._only_numbers(CUT, WHOLE, "login")


def test_a_real_password_stays_out(
    db: Any, boxes: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def cut_again(rows: list[dict[str, Any]], _conn: Any) -> Removed:
        for row in rows:
            row["body_text"] = CUT
            row["raw"] = row["raw"] | {
                "uniqueBody": {"content": CUT},
                "body": {"content": f"{CUT} history"},
            }
        return Removed(1, False)

    item = _cut(db, "m", "number")
    monkeypatch.setattr(numbers_back, "strip_passwords", cut_again)
    _run(mode="numbers_back", ids=[item], act=True)
    assert _saved(db, "numbers_back")["held"] == {item: ["still_removed"]}
    assert _text(db, item) == CUT


def test_a_value_that_is_still_there_is_not_taken_out(
    db: Any, boxes: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    item = _cut(db, "m", "number")
    monkeypatch.setattr(
        numbers_back, "strip_passwords", lambda *_: Removed(1, False, ("history",))
    )
    _run(mode="numbers_back", ids=[item], act=True)
    assert _saved(db, "numbers_back")["held"] == {item: ["takes_more_out"]}
    assert _text(db, item) == CUT


def test_a_number_is_back_in_the_conversation_too(
    db: Any, boxes: dict[str, Any], storage: Any
) -> None:
    """Not the older version with the same words: its number was taken out since."""

    def ingested() -> tuple[str, str]:
        outcome = ingest.ingest_thread(db, "email", "m", "t", T0)[0]
        source = db.execute(
            "SELECT source_id::text FROM cmap.intake_thread WHERE thread_key = 'm'"
        ).fetchone()[0]
        db.commit()
        return outcome, source

    item = _cut(db, "m", "number", WHOLE)
    first = ingested()[1]
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}'::jsonb, %s, 5)",
        (first, WHOLE),
    )
    ingest._clean_versions(db, "email", "m", Removed(1, False, ("QQQ2XYZQRS01",)))
    assert "QQQ2XYZQRS01" not in storage.objects[f"cmap/{first}/thread.json"].decode()
    db.execute(
        "UPDATE cmap.intake_item SET body_text = %s, "
        "raw = replace(raw::text, 'QQQ2XYZQRS01', %s)::jsonb WHERE id = %s",
        (CUT, PASSWORD_REMOVED, item),
    )
    assert ingested()[0] == "versioned"

    _run(mode="numbers_back", ids=[item], act=True)
    assert _text(db, item) == WHOLE
    outcome, back = ingested()
    assert outcome == "versioned" and back != first
    stored = storage.objects[f"cmap/{back}/thread.json"].decode()
    assert "QQQ2XYZQRS01" in stored and f'"reassembled_from": "{first}"' in stored
    assert ingested() == ("unchanged", back)


@pytest.mark.parametrize("count", [0, 51])
def test_it_needs_a_short_list(db: Any, boxes: dict[str, Any], count: int) -> None:
    with pytest.raises(ValueError, match="1 to 50"):
        _run(mode="numbers_back", ids=["x"] * count, act=True)
