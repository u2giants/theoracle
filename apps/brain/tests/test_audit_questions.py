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
        return aq.collect(
            client, [("a@pop.com", ["email", "teams_chat"])], {"a@pop.com": "production"}, SINCE
        )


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
    assert aq.group_of("admin") == "other"


@pytest.mark.parametrize(("origin", "source"), [("email", "mail"), ("teams_chat", "teams")])
def test_reads_only_enabled_sources(origin, source):
    paths = []

    def respond(request):
        paths.append(request.url.path)
        return _respond(request)

    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        sample, _ = aq.collect(
            client, [("a@pop.com", [origin])], {"a@pop.com": "production"}, SINCE
        )
    assert {row["source"] for _, row in sample.rows()} == {source}
    if origin == "email":
        assert not any("/chats" in path for path in paths)
    else:
        assert not any("/mailFolders" in path for path in paths)
        assert "/v1.0/users/a@pop.com/messages" not in paths


@pytest.mark.parametrize("retry", [False, True])
def test_interrupted_chat_is_unread(monkeypatch, retry):
    now = 0

    def respond(request):
        nonlocal now
        if request.url.path.endswith("/chats/chat/messages"):
            assert request.extensions["timeout"]["read"] == 5
            if retry:
                return httpx.Response(429, headers={"Retry-After": "10"})
            now = 6
        return _respond(request)

    def unexpected_sleep(delay):
        pytest.fail(f"Unexpected retry sleep of {delay}")

    monkeypatch.setattr(aq.time, "sleep", unexpected_sleep)
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        sample, stats = aq.collect(
            client, [("a@pop.com", ["teams_chat"])], {"a@pop.com": "production"},
            SINCE, clock=lambda: now, budget=5,
        )
    assert not list(sample.rows())
    assert stats["chats_read"] == 0
    assert stats["chats_unread"] == 1
    assert stats["errors"] == {"chat_messages:TimeoutError": 1}


def test_store_replaces_draw_and_seals_identifiers():
    class Register:
        def __init__(self):
            self.rows = {"old": ("candidate", '{"message_hash":"old"}', None, None)}

        def execute(self, sql, args=None):
            if sql == "DELETE FROM audit_private.question_candidates":
                self.rows.clear()
            elif args is not None:
                row_id, *content = args
                self.rows[row_id] = content

    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    sample, stats = _collect()
    register = Register()
    assert aq.store(register, pem.decode(), sample, stats) == 2
    first_ids = set(register.rows) - {"summary"}
    assert "old" not in first_ids
    assert first_ids.isdisjoint(rank for rank, _ in sample.rows())
    assert all(json.loads(register.rows[row_id][1]) == {} for row_id in first_ids)
    oaep = padding.OAEP(
        mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None
    )
    decrypted = []
    for row_id in first_ids:
        _, _, wrapped_key, cipher = register.rows[row_id]
        decrypted.append(json.loads(Fernet(private.decrypt(wrapped_key, oaep)).decrypt(cipher)))
    assert sorted(row["message_hash"] for row in decrypted) == sorted(
        row["message_hash"] for _, row in sample.rows()
    )
    assert aq.store(register, pem.decode(), sample, stats) == 2
    assert first_ids.isdisjoint(register.rows)
    assert json.loads(register.rows["summary"][1])["stored"] == 2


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
        json.loads(Fernet(private.decrypt(bytes(k), oaep)).decrypt(bytes(c)))["text"]
        for k, c in rows
    }
    assert ASK in texts
    assert all(ASK.encode() not in bytes(c) for _, c in rows)
