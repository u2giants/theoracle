"""Stage 1.3 trust boundary: stored email versions and withdrawn sample proof."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from psycopg.types.json import Json

from brain.intake import graph_mail
from brain.intake.retract import retract_intake_item
from brain.intake.screen import REDACTED_CREDENTIAL, contains_secret, screen

THREAD = "stage-1-3-synthetic"
MESSAGE = "stage-1-3-message"
LEGACY_MESSAGE = "stage-1-3-legacy"
CODES = "PO-98441202 SKU-12345678 SO-449012 BA#12345"


@pytest.fixture
def revision_db(db: Any) -> Iterator[Any]:
    yield db
    db.rollback()
    db.execute("DELETE FROM cmap.intake_item WHERE external_id IN (%s, %s)", (MESSAGE, LEGACY_MESSAGE))
    db.execute("DELETE FROM cmap.intake_thread WHERE thread_key = %s", (THREAD,))
    db.commit()


def _mail(text: str, token: str, provider_id: str = "synthetic-id") -> graph_mail.Thread:
    sent = datetime(2026, 1, 1, tzinfo=UTC).isoformat()
    message = graph_mail._item({
        "id": provider_id,
        "internetMessageId": MESSAGE,
        "conversationId": THREAD,
        "sentDateTime": sent,
        "uniqueBody": {"contentType": "text", "content": text},
        "body": {"contentType": "html", "content": f"<p>{text}</p><p>Earlier synthetic note.</p>"},
        "internetMessageHeaders": [{"name": "Proxy-Authorization", "value": token}],
    })
    return graph_mail.Thread(THREAD, "Synthetic sample", [message])


def _revisions(db: Any) -> list[tuple]:
    return db.execute(
        "SELECT revision_no, r.body_text, r.raw, r.redacted_credential_spans, r.erased_at "
        "FROM cmap.intake_item_revision r JOIN cmap.intake_item i ON i.id = r.intake_item_id "
        "WHERE i.external_id = %s ORDER BY revision_no",
        (MESSAGE,),
    ).fetchall()


def _sample_delay(db: Any, item_id: int, source_ids: list[str], proof: dict) -> None:
    db.execute(
        "INSERT INTO cmap.sample_delay (item_id, sku, licensor, approved_on, photos_on, "
        "step, reading, read_hash, source_ids) VALUES "
        "(%s, 'synthetic-item', 'synthetic-licensor', current_date, current_date, "
        "'files_sent', %s, 'synthetic-hash', %s::uuid[])",
        (item_id, Json({"proof": proof}), source_ids),
    )


def test_edit_preserves_revision_and_keeps_po_codes(revision_db: Any) -> None:
    db = revision_db
    token = "sk-" + "Q" * 24
    password = "synthetic" + "-password"
    api_key = "synthetic" + "-api-value"
    credentials = f"Authorization: Bearer {token}; password: {password}; api_key={api_key}"
    initial = f"Send the design files for {CODES}. {credentials}"
    edited = f"Design files sent for {CODES}. {credentials}"
    graph_mail.store(db, [_mail(initial, token)])
    original, = _revisions(db)
    assert original[0] == 1 and original[3] > 0
    graph_mail.store(db, [_mail(edited, token)])
    revisions = _revisions(db)
    assert [row[0] for row in revisions] == [1, 2]
    assert revisions[0] == original
    current_sql = (
        "SELECT body_text, raw, content_hash, updated_at FROM cmap.intake_item "
        "WHERE external_id = %s"
    )
    current = db.execute(current_sql, (MESSAGE,)).fetchone()
    assert current[:2] == revisions[1][1:3]
    assert current[3] is not None
    graph_mail.store(db, [_mail(edited, token, "another-mailbox-copy")])
    assert _revisions(db) == revisions
    assert db.execute(current_sql, (MESSAGE,)).fetchone() == current
    for _, body, raw, count, erased in revisions:
        assert CODES in body and CODES in raw["body"]["content"]
        assert body.count(REDACTED_CREDENTIAL) == 3
        assert raw["internetMessageHeaders"][0]["value"] == REDACTED_CREDENTIAL
        assert count > 0 and erased is None and not contains_secret(body, raw)
        assert all(secret not in repr((body, raw)) for secret in (token, password, api_key))

    source_id = str(db.execute(
        "INSERT INTO cmap.source (kind, origin, title, storage_path, sha256, bytes, external_ref) "
        "VALUES ('text', 'email', 'Synthetic sample', 'synthetic/sample', 'stage-1-3', 0, %s) "
        "RETURNING id",
        (THREAD,),
    ).fetchone()[0])
    db.execute(
        "UPDATE cmap.intake_thread SET source_id = %s WHERE origin = 'email' AND thread_key = %s",
        (source_id, THREAD),
    )
    # Late samples requires dated proof. Withdrawn proof goes, including older
    # readings missing source_ids. A finding that used neither survives.
    _sample_delay(db, 1, [source_id], {})
    _sample_delay(db, 2, [], {"files_sent": {"source_id": source_id, "quote": "Files sent."}})
    _sample_delay(db, 3, [], {})
    db.execute(
        "UPDATE cmap.intake_item SET withdrawal_reason = 'mandatory_erasure' "
        "WHERE external_id = %s",
        (MESSAGE,),
    )
    assert retract_intake_item(db, "email", MESSAGE)
    assert db.execute("SELECT item_id FROM cmap.sample_delay").fetchall() == [(3,)]
    tombstones = _revisions(db)
    assert [row[0] for row in tombstones] == [1, 2]
    assert all(body is None and raw is None and erased for _, body, raw, _, erased in tombstones)
    db.commit()
    graph_mail.store(db, [_mail(edited, token)])
    assert _revisions(db) == tombstones


def test_first_edit_backfills_a_sanitized_legacy_revision(revision_db: Any) -> None:
    db = revision_db
    # Use its own message identity since intake rows survive the shared test reset.
    fake = "AKIA" + "Q" * 16
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, body_text, raw, content_hash) "
        "VALUES ('email', %s, %s, 'Old body', %s, 'legacy')",
        (LEGACY_MESSAGE, THREAD, Json({"subject": fake})),
    )
    thread = _mail("Edited body", fake)
    thread.items[0].external_id = LEGACY_MESSAGE
    graph_mail.store(db, [thread])
    rows = db.execute(
        "SELECT revision_no, r.body_text, r.raw FROM cmap.intake_item_revision r "
        "JOIN cmap.intake_item i ON i.id = r.intake_item_id "
        "WHERE i.external_id = %s ORDER BY revision_no",
        (LEGACY_MESSAGE,),
    ).fetchall()
    assert [row[:2] for row in rows] == [(1, "Old body"), (2, "Edited body")]
    assert rows[0][2] == {"subject": REDACTED_CREDENTIAL}
    assert fake not in repr(rows)


@pytest.mark.parametrize("code", CODES.split())
def test_screen_preserves_order_codes_and_is_idempotent(code: str) -> None:
    text = f"Password: 'two synthetic words' {code} ready."
    raw = {"headers": {"api_key": {"nested": ["synthetic", 123]}}, "html": f"<p>{text}</p>"}
    body, cleaned, digest, drop = screen(text, raw, "original")
    assert drop is None and body == f"{REDACTED_CREDENTIAL} {code} ready."
    assert cleaned["headers"]["api_key"] == REDACTED_CREDENTIAL
    assert cleaned["html"] == f"<p>{body}</p>"
    assert raw["headers"]["api_key"] == {"nested": ["synthetic", 123]}
    assert screen(body, cleaned, digest) == (body, cleaned, digest, None)
