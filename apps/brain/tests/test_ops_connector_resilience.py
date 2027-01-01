"""Collector recovery and copy withdrawal against the real operational ledger."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import uuid4

import httpx
import psycopg
import pytest
from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from brain.config import get_settings
from brain.intake import collect, graph_mail, mail_copies
from ops import intake_bridge
from ops.intake_adapter import Message


@pytest.mark.parametrize("origin,error,disposition", [
    ("email", {"code": "InvalidAuthenticationToken", "message": "expired"},
     "collector_credential_expired"),
    ("email", {"code": "InvalidAuthenticationToken", "message": "Token was revoked"},
     "collector_credential_revoked"),
    ("clickup", {"code": "OAUTH_019"}, "collector_unauthorized"),
])
def test_401_receipt_retains_last_good_watermark(ops_db, origin, error, disposition):
    now = datetime.now(UTC)
    person = collect.Person(str(uuid4()), "test@invalid.example", "Test", [origin], 7, now, now)
    response = httpx.Response(401, json={"error": error}, request=httpx.Request("GET", "https://example.invalid"))
    last_good = (now - timedelta(days=8)).isoformat()
    collect._auth_alert(ops_db, origin, person, httpx.HTTPStatusError(
        "unauthorized", request=response.request, response=response,
    ), last_good)
    assert ops_db.execute(
        "SELECT r.raw_meta FROM ops.evidence_revision r JOIN ops.evidence_item i ON i.id = r.evidence_id "
        "WHERE i.origin = 'intake_receipt' AND i.external_id = %s",
        (f"connector_auth:{origin}:{person.employee_id}",),
    ).fetchone() == ({"last_good": last_good, "disposition": disposition},)


@pytest.mark.parametrize("origin", ["email", "clickup"])
def test_collector_catches_up_from_last_good_after_401(ops_dsn, monkeypatch, origin):
    now = datetime.now(UTC)
    last_good = now - timedelta(days=9)
    employee = str(uuid4())
    person = collect.Person(employee, f"{employee}@invalid.example", "Test", [origin], 7, now, now)
    monkeypatch.setattr(collect, "_roster", lambda *args: [person])
    monkeypatch.setattr(collect, "_history_reads_running", lambda *args: set())
    windows = []

    def fetch(conn, roster_person, since):
        windows.append(since)
        if len(windows) == 1:
            request = httpx.Request("GET", "https://example.invalid")
            raise httpx.HTTPStatusError("unauthorized", request=request,
                                        response=httpx.Response(401, request=request))
        return collect.PartitionResult()

    monkeypatch.setitem(collect.FETCHERS, origin, fetch)
    with psycopg.connect(ops_dsn) as conn:
        conn.execute(
            "UPDATE cmap.connector_state SET cursor = jsonb_build_object(%s::text, %s::text), "
            "status = 'healthy', backoff_until = NULL WHERE origin = %s",
            (employee, last_good.isoformat(), origin),
        )
    try:
        assert collect.run_collect(get_settings())["partitions_failed"] == 1
        with psycopg.connect(ops_dsn) as conn:
            assert conn.execute(
                "SELECT cursor->>%s FROM cmap.connector_state WHERE origin = %s", (employee, origin),
            ).fetchone() == (last_good.isoformat(),)
            if origin == "email":
                assert conn.execute(
                    "SELECT state FROM cmap.mailbox_freshness WHERE mailbox = %s", (person.email,),
                ).fetchone() == ("stale",)
            conn.execute(
                "UPDATE cmap.connector_state SET backoff_until = now() - interval '1 second' "
                "WHERE origin = %s", (origin,),
            )
        assert collect.run_collect(get_settings())["partitions_ok"] == 1
        assert windows == [last_good - collect.CLOCK_SKEW_OVERLAP] * 2
    finally:
        with psycopg.connect(ops_dsn) as conn:
            conn.execute("DELETE FROM cmap.mailbox_freshness WHERE mailbox = %s", (person.email,))
            conn.execute(
                "DELETE FROM ops.evidence_item WHERE origin = 'intake_receipt' AND external_id IN (%s, %s)",
                (f"connector_auth:{origin}:{employee}", f"mailbox_stall:{employee}"),
            )


def _mail_copy(conn, external, mailbox, provider_id, *, full=False):
    now = datetime.now(UTC)
    body = "SKU T-204 PO 583221"
    raw = {"uniqueBody": {"content": body}}
    if full:
        raw["body"] = {"content": body + " is available.", "contentType": "text"}
    return mail_copies.record_occurrence(
        conn, tenant_id="test-tenant", mailbox=mailbox, provider_id=provider_id,
        internet_id=external, thread_key=external, sender="test@invalid.example", subject="Test",
        sent_at=now, body_text=body, folder_id="inbox", allowed_employee_ids=[],
        observed_at=now, raw=raw,
    )


def test_header_recovery_and_true_last_copy_removal(ops_db):
    external = f"<{uuid4()}@invalid.example>"
    first, second = f"{uuid4()}@invalid.example", f"{uuid4()}@invalid.example"
    _mail_copy(ops_db, external, first, "a")

    def revisions():
        return ops_db.execute(
            "SELECT r.raw_meta->>'full_body', r.body_text FROM ops.evidence_revision r "
            "JOIN ops.evidence_item i ON i.id = r.evidence_id WHERE i.origin = 'mail' "
            "AND i.external_id = %s ORDER BY r.revision_no", (external,),
        ).fetchall()

    assert revisions() == [("false", "SKU T-204 PO 583221")]
    _mail_copy(ops_db, external, first, "a", full=True)
    _mail_copy(ops_db, external, second, "b", full=True)
    assert revisions()[-1] == ("true", "SKU T-204 PO 583221 is available.")
    assert mail_copies.remove_occurrence(
        ops_db, "test-tenant", first, "a", reason="folder_removal", evidence={},
    ) == "copy_removed"
    assert ops_db.execute(
        "SELECT retracted_at FROM ops.evidence_item WHERE origin = 'mail' AND external_id = %s",
        (external,),
    ).fetchone() == (None,)
    assert mail_copies.remove_occurrence(
        ops_db, "test-tenant", second, "b", reason="folder_removal", evidence={},
    ) == "last_copy_retracted"
    assert ops_db.execute(
        "SELECT retracted_at IS NOT NULL FROM ops.evidence_item WHERE origin = 'mail' AND external_id = %s",
        (external,),
    ).fetchone() == (True,)


def test_moved_message_404_is_an_incomplete_snapshot_not_a_withdrawal(ops_db):
    from brain.graph_ms import GraphPagingError

    external = f"<{uuid4()}@invalid.example>"
    _mail_copy(ops_db, external, "mailbox", "old")
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(404))) as client:
        with pytest.raises(GraphPagingError):
            graph_mail._fetch_one(client, "https://example.invalid/messages", "old")
    assert ops_db.execute(
        "SELECT o.usable FROM ops.evidence_occurrence o JOIN ops.evidence_item i ON i.id = o.evidence_id "
        "WHERE i.external_id = %s", (external,),
    ).fetchone() == (True,)


def test_simultaneous_copy_addition_and_removal(ops_dsn):
    external = uuid4().hex
    with psycopg.connect(ops_dsn) as conn:
        intake_bridge.publish(conn, Message("mail", external, "PO 583221", "first", "a"))
    in_transaction = Event()
    withdrawing = Event()

    def add():
        with psycopg.connect(ops_dsn) as conn:
            conn.execute("SET LOCAL lock_timeout = '3s'")
            intake_bridge.publish(conn, Message("mail", external, "PO 583221", "second", "b"))
            in_transaction.set()
            assert withdrawing.wait(2)

    def remove():
        assert in_transaction.wait(2)
        with psycopg.connect(ops_dsn) as conn:
            conn.execute("SET LOCAL lock_timeout = '3s'")
            withdrawing.set()
            intake_bridge.withdraw(conn, "mail", external, "first", "a")

    try:
        with ThreadPoolExecutor(2) as pool:
            writer, revoker = pool.submit(add), pool.submit(remove)
            writer.result()
            revoker.result()
        with psycopg.connect(ops_dsn) as conn:
            assert conn.execute(
                "SELECT o.mailbox_or_channel FROM ops.evidence_occurrence o "
                "JOIN ops.evidence_item i ON i.id = o.evidence_id "
                "WHERE i.external_id = %s AND i.retracted_at IS NULL AND o.usable", (external,),
            ).fetchall() == [("second",)]
    finally:
        with psycopg.connect(ops_dsn) as conn:
            conn.execute("DELETE FROM ops.evidence_item WHERE origin = 'mail' AND external_id = %s", (external,))
