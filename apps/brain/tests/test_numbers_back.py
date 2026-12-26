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

CUT = f"{PASSWORD_REMOVED} <https://t1.co/a>"
WHOLE = "zebra <https://t1.co/z>"  # what the mailbox answers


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
    item, other = _cut(db, "one", "a"), _cut(db, "two", "a")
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
        ("trash", CUT, "deleted_by_someone"),
        ("gone", CUT, "unreadable"),
        ("secretly", CUT, "marked_private"),
        ("a", WHOLE, "nothing_removed"),
    ],
)
def test_any_other_difference_leaves_the_email_alone(
    db: Any, boxes: dict[str, Any], box: str, text: str, why: str
) -> None:
    item = _cut(db, "m", box, text)
    _run(mode="numbers_back", ids=[item], act=True)
    assert any(kind.startswith(why) for kind in _saved(db, "numbers_back")["held"][item])
    assert _text(db, item) == text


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

    item = _cut(db, "m", "a")
    monkeypatch.setattr(numbers_back, "strip_passwords", cut_again)
    _run(mode="numbers_back", ids=[item], act=True)
    assert _saved(db, "numbers_back")["held"] == {item: ["still_removed"]}
    assert _text(db, item) == CUT


@pytest.mark.parametrize("count", [0, 51])
def test_it_needs_a_short_list(db: Any, boxes: dict[str, Any], count: int) -> None:
    with pytest.raises(ValueError, match="1 to 50"):
        _run(mode="numbers_back", ids=["x"] * count, act=True)
