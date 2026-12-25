"""The read-only check of held email copies (#2271)."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from brain.intake import collect, held_copies, mail_copies

T0 = datetime(2026, 12, 1, tzinfo=UTC)
PRIVATE = ("Priya", "zebra", "example.test", "box-", "secret-host", "Subjectline")


@pytest.mark.parametrize(
    ("a", "b", "kind"),
    [
        ("a b", "a b\r\n", "same"),
        ("a  b", "a b", "spacing"),
        ("see https://x.co/1 ok", "see <https://y.co/2?z> ok", "links"),
        ("Hi, Bo", "hi Bo.", "punctuation"),
        ("ok thanks", "ok thanks From: x", "more_after"),
        ("ok thanks", "Caution: ok thanks", "more_before"),
        ("ok thanks", "Caution: ok thanks. Bye", "more_around"),
        ("pay 100 now", "pay 900 now", "words_60"),
        ("pay 100", "pay 1000", "words_50"),
        ("", "x", "one_empty"),
    ],
)
def test_the_mildest_difference_is_named(a: str, b: str, kind: str) -> None:
    assert held_copies.compare(a, b) == held_copies.compare(b, a) == kind


def _held(db: Any, name: str, boxes: list[str]) -> str:
    item = ""
    for n, box in enumerate(boxes):
        item = mail_copies.record_occurrence(
            db,
            tenant_id="tenant-test",
            mailbox=f"box-{box}@example.test",
            provider_id=f"{name}-{box}",
            internet_id=f"<{name}@example.test>",
            thread_key=name,
            sender="Priya@example.test",
            subject="Subjectline",
            sent_at=T0,
            body_text=f"zebra {n}",
            folder_id="inbox",
            allowed_employee_ids=[],
            observed_at=T0,
            raw={"id": f"{name}-{box}", "uniqueBody": {"content": f"zebra {n}"}},
        )
        # A withdrawn email records no further copy; the real ones are held only.
        db.execute(
            "UPDATE cmap.intake_item SET retracted_at = NULL, suppress_recollect = false, "
            "withdrawal_reason = NULL WHERE id = %s",
            (item,),
        )
    return str(item)


@pytest.fixture
def asked(db: Any, monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    db.execute(
        "TRUNCATE cmap.mail_occurrence, cmap.mailbox_freshness, "
        "cmap.intake_item, cmap.intake_thread"
    )
    db.execute(
        "INSERT INTO cmap.connector_state (origin) VALUES ('email') ON CONFLICT DO NOTHING"
    )
    db.commit()
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if "gone" in path:
            return httpx.Response(404, json={"error": {"message": "box-gone@example.test"}})
        if "broken" in path:
            raise httpx.ConnectError("secret-host box-broken@example.test")
        own = "zebra 0 more" if "box-b@" in path else "zebra 0"
        return httpx.Response(
            200,
            json={
                "from": {"emailAddress": {"name": "Priya", "address": "priya@example.test"}},
                "uniqueBody": {"content": own},
                "body": {"content": "zebra 0 more"},
            },
        )

    real = httpx.Client
    monkeypatch.setattr(
        collect.httpx, "Client", lambda **kw: real(transport=httpx.MockTransport(answer))
    )
    return seen


def _run(ids: list[str]) -> None:
    collect.handle_intake_collect({"payload": {"mode": "held_copy_check", "item_ids": ids}})


def _saved(db: Any) -> dict[str, Any]:
    report = db.execute(
        "SELECT cursor->'held_copy_check' FROM cmap.connector_state WHERE origin = 'email'"
    ).fetchone()[0]
    db.commit()
    return report


def _snapshot(db: Any) -> list[Any]:
    rows = [
        db.execute(f"SELECT to_jsonb(t) FROM cmap.{table} t ORDER BY id").fetchall()
        for table in ("intake_item", "mail_occurrence", "job", "source")
    ]
    db.commit()
    return rows


def test_check_reports_categories_and_nothing_personal(
    db: Any, asked: list[httpx.Request], caplog: pytest.LogCaptureFixture
) -> None:
    held = _held(db, "one", ["a", "b", "broken", "gone"])
    refused = _held(db, "two", ["c", "denied"])
    db.execute(
        "INSERT INTO cmap.mailbox_freshness (tenant_id, mailbox, state) "
        "VALUES ('tenant-test', 'box-denied@example.test', 'denied')"
    )
    db.commit()
    before = _snapshot(db)
    with caplog.at_level(logging.INFO):
        _run([held, refused])
    assert _snapshot(db) == before
    saved = _saved(db)
    assert saved["items"][held] == [
        "stored_text:same stored_full:none sender:same chars:7/7",
        "stored_text:more_after stored_full:none sender:same "
        "copies_text:more_after copies_full:same chars:7/12",
        "unreadable",
        "unreadable",
    ]
    assert len(saved["items"][refused]) == 1
    assert all(r.method == "GET" and "denied" not in r.url.path for r in asked)
    for text in (json.dumps(saved), caplog.text):
        assert "stored_text:more_after" in text
        assert not [word for word in PRIVATE if word.lower() in text.lower()]


def test_check_is_bounded_in_emails_copies_and_time(
    db: Any, asked: list[httpx.Request], monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [_held(db, f"m{n}", ["a", "b"]) for n in range(21)]
    many = _held(db, "many", ["a", "b", "c", "d", "e", "f"])
    plain = _held(db, "plain", ["a"])  # one copy, never held, so never read
    db.commit()
    _run([many, plain])
    assert len(asked) == held_copies.MAX_COPIES
    asked.clear()
    _run(ids)
    assert len(asked) == 2 * held_copies.MAX_ITEMS
    asked.clear()
    monkeypatch.setattr(held_copies, "CHECK_SECONDS", -1.0)
    _run(ids)
    assert asked == []
    assert _saved(db)["stopped_early"] is True
