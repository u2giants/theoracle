"""B2 pre-storage credential screen (plan_oracle_evidence_refactor.md, #768).

Leak: a credential in the body, subject, headers or an attachment name never
reaches cmap.intake_item. Restart: re-collecting the same item after a
crash or replay never writes the credential back, and a row stored before
the screen existed is still masked before any source is built.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from brain.intake import graph_chats, graph_mail
from brain.intake.ingest import render_thread
from brain.intake.screen import EMPTY_HASH, contains_secret, screen
from brain.migrate import migrate

# Built at runtime so no credential-shaped literal sits in the repository.
FAKE_KEY = "AKIA" + "Q" * 16
FAKE_PW = "pass" + "word: " + "hunter" + "2x9"
T0 = datetime(2026, 11, 5, 10, tzinfo=UTC)
KEY = "syn-b2-screen"


def mail(mid: str, text: str = "synthetic words", **kw: Any) -> dict[str, Any]:
    m = {
        "id": mid,
        "internetMessageId": f"<{mid}@example.test>",
        "conversationId": KEY,
        "subject": "synthetic subject",
        "from": {"emailAddress": {"address": "sender@example.test", "name": "S"}},
        "receivedDateTime": "2026-11-05T10:00:00Z",
        "sentDateTime": "2026-11-05T10:00:00Z",
        "isDraft": False,
        "uniqueBody": {"contentType": "text", "content": text},
    }
    m.update(kw)
    return m


@pytest.mark.parametrize(
    "where",
    ["body", "subject", "header", "html", "filename"],
)
def test_screen_catches_every_field(where: str) -> None:
    raw: dict[str, Any] = {"subject": "ok"}
    body = "plain words"
    if where == "body":
        body = f"use {FAKE_KEY} please"
    elif where == "subject":
        raw["subject"] = FAKE_PW
    elif where == "header":
        raw["internetMessageHeaders"] = [{"name": "X-Key", "value": FAKE_KEY}]
    elif where == "html":
        raw["body"] = {"content": f"<div style='display:none'>{FAKE_KEY}</div>"}
    else:
        raw["attachments"] = [{"name": f"{FAKE_KEY}.txt"}]
    out = screen(body, raw, "h")
    assert out == ("", {}, EMPTY_HASH, "secret")
    assert FAKE_KEY not in repr(out) and "hunter" not in repr(out)


def test_screen_keeps_clean_items_and_short_replies() -> None:
    for text in (
        "Approved.",
        "No, reject it.",
        "同意",
        "Sí, de acuerdo",
        "Token ring order #12",
    ):
        assert screen(text, {"subject": "Re: PO"}, "h") == (
            text,
            {"subject": "Re: PO"},
            "h",
            None,
        )


def _rows(db: Any, origin: str) -> list[tuple]:
    return db.execute(
        "SELECT external_id, body_text, raw::text, content_hash, drop_reason "
        "FROM cmap.intake_item WHERE origin = %s AND thread_key = %s ORDER BY external_id",
        (origin, KEY),
    ).fetchall()


def _cleanup(db: Any) -> None:
    db.execute("DELETE FROM cmap.intake_item WHERE thread_key = %s", (KEY,))
    db.execute("DELETE FROM cmap.intake_thread WHERE thread_key = %s", (KEY,))
    db.commit()


def test_mail_store_never_persists_credential_and_restart_keeps_it_out(db: Any) -> None:
    migrate()
    _cleanup(db)
    try:
        bad = graph_mail._item(
            mail(
                "b2m1",
                "see header",
                internetMessageHeaders=[{"name": "X", "value": FAKE_KEY}],
            )
        )
        good = graph_mail._item(mail("b2m2", "Approved, ship Friday."))
        th = graph_mail.Thread(KEY, "s", [bad, good])
        graph_mail.store(db, [th])
        # Restart / replay: the same delta arrives again, and a later edit
        # removes the credential; the row must stay blanked either way.
        graph_mail.store(db, [th])
        clean_again = graph_mail._item(mail("b2m1", "edited, no key"))
        graph_mail.store(db, [graph_mail.Thread(KEY, "s", [clean_again, good])])
        rows = _rows(db, "email")
        dump = repr(
            db.execute(
                "SELECT row_to_json(i)::text FROM cmap.intake_item i WHERE thread_key = %s",
                (KEY,),
            ).fetchall()
        )
        assert FAKE_KEY not in dump
        assert rows[0][1:] == ("", "{}", EMPTY_HASH, "secret")
        assert rows[1][1] == "Approved, ship Friday." and rows[1][4] is None
    finally:
        _cleanup(db)


def test_chat_store_never_persists_credential(db: Any) -> None:
    migrate()
    _cleanup(db)
    try:
        it = graph_chats.Item(
            "b2c1", KEY, None, T0, f"key {FAKE_KEY}", {"body": FAKE_KEY}, "h"
        )
        graph_chats.store(db, [graph_chats.Thread(KEY, "chat", [it])])
        assert FAKE_KEY not in repr(_rows(db, "teams_chat"))
        assert _rows(db, "teams_chat")[0][4] == "secret"
    finally:
        _cleanup(db)


def test_legacy_unscreened_row_is_masked_before_any_source() -> None:
    rows = [
        {
            "author_ref": None,
            "sent_at": T0,
            "collected_at": T0,
            "drop_reason": None,
            "body_text": f"old {FAKE_KEY}",
            "raw": {},
        },
        {
            "author_ref": None,
            "sent_at": T0,
            "collected_at": T0,
            "drop_reason": None,
            "body_text": "fine",
            "raw": {"from": {"emailAddress": {"name": FAKE_PW}}},
        },
        {
            "author_ref": None,
            "sent_at": T0,
            "collected_at": T0,
            "drop_reason": None,
            "body_text": "Approved.",
            "raw": {},
        },
    ]
    out = render_thread(rows, "email", T0)
    assert FAKE_KEY not in out and "hunter" not in out and "Approved." in out
    assert contains_secret(None, {"x": [FAKE_KEY]})
