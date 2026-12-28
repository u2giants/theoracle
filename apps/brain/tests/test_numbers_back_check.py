"""Mailbox replacements must account for every mark, including in quoted mail."""

from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from brain.intake import numbers_back
from brain.intake.passwords import PASSWORD_REMOVED as CUT
from brain.intake.passwords import Removed

ITEM = "QQQ2XYZQRS01"


@pytest.mark.parametrize(
    ("stored", "checked", "expected"),
    [
        (CUT, "zebra", None),
        (f"{CUT} {CUT}", f"{ITEM} zebra", None),
        (f"{CUT} {CUT}", f"{ITEM} {CUT}", f"{ITEM} {CUT}"),
        (f"{CUT} {CUT}", f"{ITEM} 7000123", f"{ITEM} 7000123"),
        (f"Login code {CUT}", "Login code 7000123", None),
        (f"RFQ\n{CUT}", "RFQ\nQQ1X234-5678", "RFQ\nQQ1X234-5678"),
        (CUT, "QQ1X234-5678", None),
        (f"{CUT} https://a.test", f"{ITEM} https://b.test", f"{ITEM} https://a.test"),
    ],
)
def test_each_restored_value(stored: str, checked: str, expected: str | None) -> None:
    assert numbers_back._restore_numbers(stored, checked, checked) == expected


@pytest.mark.parametrize("history", [None, CUT])
def test_mailbox_history_is_never_added_unchecked(
    monkeypatch: pytest.MonkeyPatch, history: str | None
) -> None:
    pool = Mock()
    pool.connection.return_value = nullcontext(Mock())
    monkeypatch.setattr(numbers_back, "_items", lambda *_: [{"id": "1"}])
    monkeypatch.setattr(numbers_back, "strip_passwords", lambda *_: Removed(0, False))
    raw = {"uniqueBody": {"content": CUT}}
    if history is not None:
        raw["body"] = {"content": history}
    message = {
        "uniqueBody": {"content": ITEM},
        "body": {"content": "zebra"},
        "capture_gap": {"reason": "oversize"},
    }
    result = numbers_back._checked(pool, "1", "thread", message, CUT, raw)
    if history is None:
        assert result == (ITEM, {"uniqueBody": {"content": ITEM}})
    else:
        assert result == "unknown_number"
