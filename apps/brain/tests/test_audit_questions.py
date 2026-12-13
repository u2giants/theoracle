import json
import os
from datetime import UTC, datetime

import httpx
import psycopg
import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from brain.eval import audit_questions as aq

SINCE = datetime(2026, 9, 10, tzinfo=UTC)
NEW = "2026-10-01T00:00:00Z"
ASK = "Has the factory given us a ship date for this order?"


def _respond(request):
    path = request.url.path.removeprefix("/v1.0")
    if "/mailFolders/" in path:
        return httpx.Response(200, json={"id": path.rsplit("/", 1)[-1]})
    if path == "/users/a@pop.com":
        return httpx.Response(200, json={"id": "user-a"})

    def mail(i, sender, text, folder="inbox"):
        return {
            "id": i,
            "parentFolderId": folder,
            "receivedDateTime": NEW,
            "from": {"emailAddress": {"address": sender}},
            "uniqueBody": {"content": text},
        }

    bodies = {
        "/users/a@pop.com/messages": [
            mail("1", "a@pop.com", ASK),
            mail("2", "vendor@else.com", ASK),
            mail("3", "a@pop.com", "Thanks, all good."),
            mail("4", "a@pop.com", ASK, "junkemail"),
            mail("5", "a@pop.com", "Where is MTC6XSWMD01 right now?"),
        ],
        "/users/a@pop.com/chats": [{"id": "chat"}],
        "/chats/chat/messages": [
            {
                "id": "m",
                "messageType": "message",
                "createdDateTime": NEW,
                "from": {"user": {"id": "user-a"}},
                "body": {"content": "<p>这个订单的交期是什么时候？请确认一下</p>"},
            }
        ],
    }
    return httpx.Response(200, json={"value": bodies[path]})


def _collect():
    with httpx.Client(transport=httpx.MockTransport(_respond)) as client:
        return aq.collect(client, ["a@pop.com"], {"a@pop.com": "production"}, SINCE)


def test_keeps_only_staff_questions():
    sample, stats = _collect()
    rows = [row for _, row in sample.rows()]
    assert sorted((r["source"], r["language"]) for r in rows) == [
        ("mail", "english"),
        ("teams", "mandarin"),
    ]
    assert all("conflicting_ship_dates" in r["exception_types"] for r in rows)
    assert stats["mailboxes_full"] == 1 and stats["chats_read"] == 1
    assert "pop.com" not in json.dumps(stats)


def test_departments_follow_directory_roles():
    assert aq.group_of("creative designer-Lic") == "design"
    assert aq.group_of("project manager-Lic") == "licensing"
    assert aq.group_of("QC|Employee") == "quality_control"
    assert aq.group_of("production coordinator|QC") == "quality_control"
    assert aq.group_of("admin") == "other"


@pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs Postgres")
def test_stored_text_is_sealed_to_the_auditor():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    sample, stats = _collect()
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        assert aq.store(conn, pem.decode(), sample, stats) == 2
        rows = conn.execute(
            "SELECT wrapped_key, cipher FROM audit_private.question_candidates "
            "WHERE kind = 'candidate'"
        ).fetchall()
        conn.rollback()
    oaep = padding.OAEP(
        mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None
    )
    texts = {
        Fernet(private.decrypt(bytes(k), oaep)).decrypt(bytes(c)).decode()
        for k, c in rows
    }
    assert ASK in texts
    assert all(ASK.encode() not in bytes(c) for _, c in rows)
