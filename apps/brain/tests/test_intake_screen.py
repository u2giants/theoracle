"""B2 pre-storage credential screen (plan_oracle_evidence_refactor.md, #768).

Leak: a credential in the body, subject, headers or an attachment name never
reaches cmap.intake_item. Restart: re-collecting the same item after a
crash or replay never writes the credential back, and a row stored before
the screen existed is still masked before any source is built.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest

from brain.intake import clickup, gate, graph_chats, graph_mail
from brain.intake.ingest import _turns
from brain.intake.screen import EMPTY_HASH, REDACTED_CREDENTIAL, contains_secret, screen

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
    ["body", "subject", "header", "named_header", "header_map", "html", "filename"],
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
    elif where == "named_header":
        raw["internetMessageHeaders"] = [{"name": "X-Api-Key", "value": "opaque-value"}]
    elif where == "header_map":
        raw["headers"] = {"x-api-key": "opaque-value"}
    elif where == "html":
        raw["body"] = {"content": f"<div style='display:none'>{FAKE_KEY}</div>"}
    else:
        raw["attachments"] = [{"name": f"{FAKE_KEY}.txt"}]
    out = screen(body, raw, "h")
    safe_body, safe_raw, digest, drop = out
    assert REDACTED_CREDENTIAL in repr(out)
    assert drop is None and digest != "h" and not contains_secret(safe_body, safe_raw)
    assert "opaque-value" not in repr(safe_raw)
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


def test_collectors_blank_secret_thread_titles() -> None:
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    item = graph_mail._item(mail("title-test"))
    graph_mail.store(conn, [graph_mail.Thread(KEY, FAKE_PW, [item])])
    # The last call records the thread digest; the thread upsert is before it.
    assert cursor.execute.call_args_list[-2].args[1]["title"] is None

    cursor.reset_mock()
    chat_item = graph_chats.Item("title-test", KEY, None, T0, "clean", {}, "h")
    graph_chats.store(conn, [graph_chats.Thread(KEY, FAKE_PW, [chat_item])])
    assert cursor.execute.call_args_list[-1].args[1]["title"] is None

    conn.execute.return_value.fetchone.return_value = (None,)
    clickup.store_task(conn, {"id": KEY, "name": FAKE_PW}, [])
    assert conn.execute.call_args.args[1]["title"] is None


def test_gate_prompt_masks_legacy_items_and_title() -> None:
    conn = MagicMock()
    conn.execute.return_value.fetchall.side_effect = [
        [("email", KEY, FAKE_PW, None)],
        [
            (None, FAKE_PW, {}, []),
            (None, "legacy private text", {"headers": [{"name": "X-Api-Key", "value": "opaque"}]}, []),
            (None, "Approved, ship Friday.", {}, []),
        ],
    ]
    (cand,) = gate._load_gate_candidates(conn)
    items = cand["items"]
    assert items[:2] == [
        {"author_ref": None, "body_text": "[message removed]", "raw": {}},
    ] * 2
    header = gate.thread_metadata_header(cand["origin"], cand["title"], items)
    prompt = gate.build_gate_prompt(header, gate.gate_slices([it["body_text"] for it in items]))
    assert FAKE_PW not in prompt
    assert "legacy private text" not in prompt
    assert "Approved, ship Friday." in prompt


def _cleanup(db: Any) -> None:
    db.execute("DELETE FROM cmap.intake_item WHERE thread_key = %s", (KEY,))
    db.execute("DELETE FROM cmap.intake_thread WHERE thread_key = %s", (KEY,))
    db.commit()


def test_mail_store_never_persists_credential_and_restart_keeps_it_out(db: Any) -> None:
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
        # Replaying the delta and then a clean edit cannot bring back the key.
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
        assert rows[0][1] == "edited, no key" and rows[0][4] is None
        assert rows[1][1] == "Approved, ship Friday." and rows[1][4] is None
    finally:
        _cleanup(db)


def test_chat_store_never_persists_credential(db: Any) -> None:
    _cleanup(db)
    try:
        it = graph_chats.Item(
            "b2c1", KEY, None, T0, f"key {FAKE_KEY}", {"body": FAKE_KEY}, "h"
        )
        graph_chats.store(db, [graph_chats.Thread(KEY, "chat", [it])])
        assert FAKE_KEY not in repr(_rows(db, "teams_chat"))
        assert _rows(db, "teams_chat")[0][1] == f"key {REDACTED_CREDENTIAL}"
        assert _rows(db, "teams_chat")[0][4] is None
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
    out = str(_turns(rows, "email", T0))
    assert FAKE_KEY not in out and "hunter" not in out and "Approved." in out
    assert contains_secret(None, {"x": [FAKE_KEY]})


def test_ingest_run_reblanks_refilled_secret_row(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.config import get_settings
    from brain.intake import ingest

    monkeypatch.setenv("BRAIN_INTAKE_MAX_USD", "5")
    get_settings.cache_clear()
    _cleanup(db)
    try:
        db.execute(
            "INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at, "
            "body_text, raw, content_hash, drop_reason) VALUES ('clickup', 'b2r1', %s, "
            "now(), %s, %s::jsonb, 'h', 'secret')",
            (KEY, f"key {FAKE_KEY}", '{"k": "' + FAKE_KEY + '"}'),
        )
        db.commit()
        out = ingest.run(get_settings(), run_gate=False)
        assert out.get("secret_reblanked", 0) >= 1
        assert _rows(db, "clickup")[0][1:] == ("", "{}", EMPTY_HASH, "secret")
    finally:
        _cleanup(db)


def test_legacy_rows_screened_and_blanked(db: Any) -> None:
    """B2 (#768): rows stored before screening are marked secret and blanked."""
    from psycopg.types.json import Json

    from brain.intake.ingest import screen_legacy_rows

    cred = "pass" + "word: hunter" + "22"
    with db.cursor() as cur:
        cur.execute("DELETE FROM cmap.intake_item WHERE origin = 'email'")
        for ext, raw in (
            ("leg1", {"body": {"content": "Hi\n" + cred}}),
            ("leg2", {"body": {"content": "Ship PO 4471 Friday."}}),
        ):
            cur.execute(
                "INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at, "
                "body_text, raw, content_hash) VALUES ('email', %s, 't', now(), 'Hi', %s, 'h')",
                (ext, Json(raw)),
            )
    db.commit()
    assert screen_legacy_rows(db, storage=MagicMock()) == 1
    assert screen_legacy_rows(db, storage=MagicMock()) == 0  # restart-safe
    rows = dict(
        (r[0], r[1:])
        for r in db.execute(
            "SELECT external_id, drop_reason, body_text, raw FROM cmap.intake_item "
            "WHERE origin = 'email'"
        ).fetchall()
    )
    assert rows["leg1"] == ("secret", "", {}) and rows["leg2"][0] is None


def test_derived_text_redaction_keeps_other_bytes() -> None:
    from brain.intake.ingest import CREDENTIAL_REMOVED, _redact, _redact_text

    cred = "pass" + "word: hunter" + "22"
    chunk = "Ship PO 4471.\\n" + cred + "\\nThanks"
    out = _redact_text(chunk)
    assert "hunter22" not in out and out.startswith("Ship PO 4471.\\n")
    assert out.endswith(CREDENTIAL_REMOVED + "\\nThanks")
    turns = [{"speaker": "A", "text": "Hi\n" + cred}]
    assert "hunter22" not in str(_redact(turns)) and _redact(turns)[0]["speaker"] == "A"
    assert _redact_text("Ship PO 4471.") == "Ship PO 4471."


class _OneFile:
    """Storage holding one thread file; ``error`` is raised on download."""

    def __init__(self, data: bytes = b"[]", error: Exception | None = None) -> None:
        self.data, self.error = data, error

    def download(self, _key: str) -> bytes:
        if self.error:
            raise self.error
        return self.data

    def upload(self, _key: str, data: bytes, _content_type: str) -> None:
        self.data = data


def _legacy_chunk(db: Any) -> tuple[str, str]:
    """A stored thread file's source and one passage that still holds a password."""
    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes) VALUES "
        "('text', 'synthetic', 'cmap/' || gen_random_uuid() || '/thread.json', md5('s'), 1) "
        "RETURNING id::text"
    ).fetchone()[0]
    chunk_id = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}'::jsonb, %s, 5) RETURNING id::text",
        (source_id, FAKE_PW),
    ).fetchone()[0]
    db.commit()
    return source_id, chunk_id


def _chunk_text(db: Any, chunk_id: str) -> str:
    db.rollback()
    return db.execute("SELECT text FROM cmap.chunk WHERE id = %s", (chunk_id,)).fetchone()[0]


def test_missing_file_is_skipped(db: Any) -> None:
    from brain.intake.ingest import screen_legacy_rows
    from brain.storage import StorageError

    _, chunk_id = _legacy_chunk(db)
    screen_legacy_rows(db, storage=_OneFile(error=StorageError("gone", 404)))
    assert "hunter" not in _chunk_text(db, chunk_id)


@pytest.mark.parametrize("status", [500, 400, None, "timeout"])
def test_storage_failure_blanks_nothing(db: Any, status: Any) -> None:
    from brain.intake.ingest import screen_legacy_rows
    from brain.storage import StorageError

    error = httpx.ReadTimeout("slow") if status == "timeout" else StorageError("down", status)
    _, chunk_id = _legacy_chunk(db)
    store = _OneFile(f'[{{"text": "{FAKE_PW}"}}]'.encode(), error)
    with pytest.raises(type(error)):
        screen_legacy_rows(db, storage=store)
    assert _chunk_text(db, chunk_id) == FAKE_PW
    # Once storage answers again, the same run finds and cleans both.
    store.error = None
    screen_legacy_rows(db, storage=store)
    assert b"hunter" not in store.data
    assert "hunter" not in _chunk_text(db, chunk_id)


@pytest.mark.parametrize("data", [FAKE_PW.encode(), b"\xff" + FAKE_PW.encode()])
def test_unreadable_file_blanks_nothing(db: Any, data: bytes) -> None:
    from brain.intake.ingest import screen_legacy_rows

    source_id, chunk_id = _legacy_chunk(db)
    with pytest.raises(ValueError, match=source_id) as error:
        screen_legacy_rows(db, storage=_OneFile(data))
    assert "hunter" not in str(error.value) and error.value.__suppress_context__
    assert _chunk_text(db, chunk_id) == FAKE_PW


@pytest.mark.parametrize(
    ("code", "body", "status"),
    [
        (404, {}, None),
        (404, None, None),
        (404, {"statusCode": "404", "message": "Route GET:/x not found"}, None),
        (404, {"message": "Object not found"}, 404),
        (400, {"statusCode": "404", "message": "Object not found"}, 404),
        (400, {"statusCode": "404", "message": "Bucket not found"}, None),
        (400, {"statusCode": "400", "message": "bad"}, 400),
        (503, None, 503),
    ],
)
def test_storage_error_says_whether_the_file_is_missing(
    code: int, body: dict[str, str] | None, status: int | None
) -> None:
    from brain.storage import StorageError, SupabaseStorage

    store = SupabaseStorage("https://storage.example.test", "synthetic", "b")
    store._client = httpx.Client(
        base_url="https://storage.example.test",
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(code, text="busy") if body is None
            else httpx.Response(code, json=body)
        ),
    )
    with pytest.raises(StorageError) as error:
        store.download("cmap/x/thread.json")
    assert error.value.status == status
