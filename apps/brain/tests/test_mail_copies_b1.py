"""B1 release gates (plan_oracle_evidence_refactor.md §9, §10; issue #768).

Written before the implementation: these fail until ``brain.intake.mail_copies``
exists. No release of B1 while any of them fails.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from psycopg.types.json import Json

from brain.intake import (
    ingest,
    mail_copies,  # fails until B1 lands
)
from brain.visibility import _set_visibility, close_private_paper

TENANT = "tenant-test"
BOX_A = "a@test.invalid"
BOX_B = "b@test.invalid"
EMP_A = "00000000-0000-4000-8000-0000000000a1"
EMP_B = "00000000-0000-4000-8000-0000000000b1"
T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _reset(db: Any) -> None:
    db.execute(
        "TRUNCATE cmap.mail_occurrence, cmap.mailbox_freshness, "
        "cmap.mail_folder_cursor, cmap.intake_item, cmap.intake_thread CASCADE"
    )
    db.commit()


def _copy(db: Any, box: str, pid: str, emp: str, *, body: str = "plan") -> str:
    return mail_copies.record_occurrence(
        db,
        tenant_id=TENANT,
        mailbox=box,
        provider_id=pid,
        internet_id="<m1@example.test>",
        thread_key="conv-1",
        sender="s@example.test",
        subject="synthetic",
        sent_at=T0,
        body_text=body,
        folder_id="inbox",
        allowed_employee_ids=[emp],
        observed_at=T0,
    )


def _active(db: Any, item_id: str) -> bool:
    return db.execute(
        "SELECT retracted_at IS NULL FROM cmap.intake_item WHERE id = %s", (item_id,)
    ).fetchone()[0]


def _source(db: Any, title: str, *, map_eligible: bool = True) -> str:
    return str(
        db.execute(
            "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, map_eligible) "
            "VALUES ('text', %s, %s, md5(random()::text), 1, %s) RETURNING id::text",
            (title, f"test/{title}", map_eligible),
        ).fetchone()[0]
    )


def _mail_item(
    db: Any, *, provider_id: str, thread_key: str, body: str = "plan"
) -> str:
    return mail_copies.record_occurrence(
        db,
        tenant_id=TENANT,
        mailbox=BOX_A,
        provider_id=provider_id,
        internet_id=f"<{provider_id}@example.test>",
        thread_key=thread_key,
        sender="s@example.test",
        subject="synthetic",
        sent_at=T0,
        body_text=body,
        folder_id="inbox",
        allowed_employee_ids=[EMP_A],
        observed_at=T0,
    )


def _link_thread_source(db: Any, thread_key: str, source_id: str) -> None:
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count, source_id) "
        "VALUES ('email', %s, 'kept', 1, %s)",
        (thread_key, source_id),
    )


def _community(db: Any, title: str, source_ids: list[str] | None) -> str:
    return str(
        db.execute(
            "INSERT INTO cmap.community (level, title, report_md, findings, entity_ids, "
            "graph_version, content_hash, source_ids) "
            "VALUES (2, %s, %s, '[]'::jsonb, '{}', 1, %s, %s::uuid[]) "
            "RETURNING id::text",
            (title, f"# {title} report", title, source_ids),
        ).fetchone()[0]
    )


def test_two_copies_are_one_logical_message(db: Any) -> None:
    a = _copy(db, BOX_A, "pa", EMP_A)
    b = _copy(db, BOX_B, "pb", EMP_B)
    db.commit()
    assert a == b
    assert mail_copies.usable_copies(db, a) == [BOX_A, BOX_B]


def test_surviving_copy_keeps_message_and_narrows_rights(db: Any) -> None:
    item = _copy(db, BOX_A, "pa", EMP_A)
    _copy(db, BOX_B, "pb", EMP_B)
    before = mail_copies.current_rights_version(db)
    outcome = mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "pa", reason="permission_loss", evidence={"probe": 403}
    )
    db.commit()
    assert outcome == "copy_removed"
    assert _active(db, item)
    assert mail_copies.usable_copies(db, item) == [BOX_B]
    assert mail_copies.current_rights_version(db) > before


def test_repeated_or_unrecognized_removal_preserves_other_copy(
    db: Any, monkeypatch: Any
) -> None:
    from brain.intake.collect import Person, _record_mail_copies
    from brain.intake.graph_mail import Stats

    monkeypatch.setenv("AZURE_TENANT_ID", TENANT)
    person = Person(EMP_A, BOX_A, "Synthetic", ["email"], 90, None, T0)
    item = _copy(db, BOX_A, "pa", EMP_A)
    _copy(db, BOX_B, "pb", EMP_B)
    stats = Stats(
        removed=[
            (BOX_A, "pa", "<m1@example.test>"),
            (BOX_A, "pa", "<m1@example.test>"),
            (BOX_A, "changed-id", "<m1@example.test>"),
        ]
    )
    assert _record_mail_copies(db, person, stats, present=set()) == []
    assert mail_copies.usable_copies(db, item) == [BOX_B]


def test_conflicting_copy_cannot_overwrite_the_original(db: Any) -> None:
    item = _copy(db, BOX_A, "pa", EMP_A, body="original")
    assert _copy(db, BOX_B, "pb", EMP_B, body="conflicting") == item
    assert db.execute(
        "SELECT body_text, restricted_review FROM cmap.intake_item WHERE id = %s",
        (item,),
    ).fetchone() == ("original", True)
    assert mail_copies.usable_copies(db, item) == []


def test_last_copy_loss_retracts_with_reason(db: Any) -> None:
    item = _copy(db, BOX_A, "pa", EMP_A)
    outcome = mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "pa", reason="folder_removal", evidence={"verified": True}
    )
    db.commit()
    assert outcome == "last_copy_retracted"
    assert not _active(db, item)
    reason = db.execute(
        "SELECT withdrawal_reason FROM cmap.intake_item WHERE id = %s", (item,)
    ).fetchone()[0]
    assert reason == "last_copy"


def test_mandatory_erasure_beats_later_copy(db: Any) -> None:
    item = _copy(db, BOX_A, "pa", EMP_A)
    mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "pa", reason="mandatory_erasure", evidence={"case": "x"}
    )
    db.commit()
    again = _copy(db, BOX_B, "pb", EMP_B)
    db.commit()
    assert again == item and not _active(db, item)
    assert mail_copies.usable_copies(db, item) == []


@pytest.mark.parametrize("withdrawn_first", [False, True])
@pytest.mark.parametrize("old_attachment", [False, True])
def test_a_permanent_erasure_takes_the_answer_record(
    db: Any, withdrawn_first: bool, old_attachment: bool
) -> None:
    """#2428: a withdrawal keeps who asked; an erasure leaves nothing, now or later."""
    import threading

    from brain.answer import answer as answer_mod
    from brain.intake.retract import retract_or_delete_source_data
    from brain.visibility import upsert_parent_link

    item = _copy(db, BOX_A, "pa", EMP_A)
    origin, thread, message = db.execute(
        "SELECT origin, thread_key, external_id FROM cmap.intake_item WHERE id = %s", (item,)
    ).fetchone()
    source = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, bytes, origin, external_ref, sha256) "
        "VALUES ('text', 'Private title', 't.txt', 1, %s, %s, 'trace-2428') RETURNING id::text",
        (origin, thread),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, source_id) VALUES (%s, %s, %s) "
        "ON CONFLICT (origin, thread_key) DO UPDATE SET source_id = EXCLUDED.source_id",
        (origin, thread, source),
    )
    if old_attachment:
        # A file that a newer copy replaced: the message no longer lists it.
        source = db.execute(
            "INSERT INTO cmap.source (kind, title, storage_path, bytes, origin, sha256) "
            "VALUES ('text', 'Private title', 'f.txt', 1, 'email_attachment', 'file-2437') "
            "RETURNING id::text"
        ).fetchone()[0]
        upsert_parent_link(
            db, source_id=source, origin=origin, workspace_id="graph", parent_type="message",
            parent_id=message, surface="attachment",
        )
    db.commit()

    def write() -> None:
        entry = {"id": "c1", "kind": "chunk", "source_id": source, "title": "Private title"}
        answer_mod._write_trace({
            "id": str(uuid.uuid4()), "surface": "web", "employee_id": None,
            "question_hash": "h", "mode_used": "local", "lens": None,
            "functions_consulted": [], "strategies_fired": [], "candidates_retrieved": [entry],
            "items_kept_in_budget": [], "items_dropped_by_budget": [], "context_tokens": 1,
            "supported_share": None, "latency_ms": 1, "source_ids": [source],
            "constitution_version": None,
        })

    def cleared() -> list[Any]:
        return db.execute("SELECT text_cleared_at IS NOT NULL FROM cmap.answer_trace").fetchall()

    write()
    assert cleared() == [(False,)]
    if old_attachment:
        retract_or_delete_source_data(db, [source])
        db.commit()
    if withdrawn_first:
        mail_copies.remove_occurrence(db, TENANT, BOX_A, "pa", reason="folder_removal", evidence={})
        db.commit()
        write()
        assert cleared() == [(True,), (True,)]
    mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "pa", reason="mandatory_erasure", evidence={}
    )
    # #2437: an answer recorded while the erasure is not yet committed waits for it.
    late = threading.Thread(target=write)
    late.start()
    late.join(1)
    waited = late.is_alive()
    db.commit()
    late.join(20)
    assert waited and not late.is_alive()
    write()
    assert cleared() == []


def test_mailbox_outage_preserves_authorized_history(db: Any) -> None:
    item = _copy(db, BOX_A, "pa", EMP_A)
    mail_copies.mark_verified(db, TENANT, BOX_A, T0)
    db.commit()
    # A simulated hour of throttling, on a fake clock: no real waiting.
    for minute in range(0, 61, 10):
        mail_copies.record_failure(
            db, TENANT, BOX_A, kind="throttled", at=T0 + timedelta(minutes=minute)
        )
    db.commit()
    assert _active(db, item)
    assert mail_copies.usable_copies(db, item) == [BOX_A]
    fresh = mail_copies.freshness(db, TENANT, BOX_A)
    assert fresh["state"] == "stale" and fresh["last_verified_at"] == T0


def test_revocation_during_outage(db: Any) -> None:
    item = _copy(db, BOX_A, "pa", EMP_A)
    _copy(db, BOX_B, "pb", EMP_B)
    mail_copies.mark_verified(db, TENANT, BOX_A, T0)
    mail_copies.record_failure(db, TENANT, BOX_A, kind="throttled", at=T0)
    # Grant loss mid-outage takes effect at commit despite the stale snapshot.
    mail_copies.record_failure(
        db, TENANT, BOX_A, kind="grant_lost", at=T0 + timedelta(minutes=20)
    )
    db.commit()
    assert mail_copies.usable_copies(db, item) == [BOX_B]
    assert mail_copies.freshness(db, TENANT, BOX_A)["state"] == "denied"
    # Recovery without duplicates once rights are re-verified.
    _copy(db, BOX_A, "pa", EMP_A)
    mail_copies.mark_verified(db, TENANT, BOX_A, T0 + timedelta(hours=1))
    db.commit()
    n = db.execute(
        "SELECT count(*) FROM cmap.mail_occurrence WHERE intake_item_id = %s", (item,)
    ).fetchone()[0]
    assert n == 2


def test_incomplete_page_is_not_deletion(db: Any) -> None:
    item = _copy(db, BOX_A, "pa", EMP_A)
    mail_copies.record_failure(db, TENANT, BOX_A, kind="incomplete_page", at=T0)
    db.commit()
    assert _active(db, item)
    assert mail_copies.freshness(db, TENANT, BOX_A)["state"] == "incomplete"


def test_private_exception_absent_from_shared_results(
    db: Any, monkeypatch: Any
) -> None:
    from contextlib import nullcontext
    from types import SimpleNamespace

    from brain.api import map as map_api

    monkeypatch.setattr(
        map_api, "get_pool", lambda: SimpleNamespace(connection=lambda: nullcontext(db))
    )
    _copy(db, BOX_A, "pa", EMP_A, body="private exception")
    _copy(db, BOX_B, "pb", EMP_B, body="private exception")
    db.execute(
        "INSERT INTO cmap.community (level, title, report_md, entity_ids, graph_version) "
        "VALUES (2, 'Company', '# Company' || chr(10) || chr(10) || 'private exception', '{}', 1)"
    )
    user = SimpleNamespace(employee_id=EMP_A)
    assert "private exception" in str(map_api.get_company(user))
    mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "pa", reason="permission_loss", evidence={"probe": 403}
    )
    db.commit()
    assert "private exception" not in str(map_api.get_company(user))


def test_returning_copy_reassembles_a_retracted_thread(db: Any, storage: Any) -> None:
    from brain.intake import ingest

    item = _copy(db, BOX_A, "pa", EMP_A)
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
        "VALUES ('email', 'conv-1', 'kept', 1)"
    )
    assert ingest.ingest_thread(db, "email", "conv-1", "t", T0)[0] == "created"

    for _ in range(2):
        mail_copies.remove_occurrence(
            db,
            TENANT,
            BOX_A,
            "pa",
            reason="folder_removal",
            evidence={"verified": True},
        )
        db.commit()
        assert not _active(db, item)
        assert _copy(db, BOX_A, "pa", EMP_A) == item
        assert _active(db, item)
        assert ingest.ingest_thread(db, "email", "conv-1", "t", T0)[0] == "versioned"
        db.commit()


def test_users_never_see_raw_mail_only_brain_references(db: Any, storage: Any) -> None:
    """Owner ruling 2026-12-13: answers cite email as non-raw references."""
    from brain.intake import ingest
    from brain.mail_privacy import redact_mail

    _copy(db, BOX_A, "pa", EMP_A, body="private exception terms")
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
        "VALUES ('email', 'conv-1', 'kept', 1)"
    )
    db.commit()
    ingest.ingest_thread(db, "email", "conv-1", "t", T0)
    db.commit()
    src = db.execute(
        "SELECT source_id::text FROM cmap.intake_thread WHERE thread_key = 'conv-1'"
    ).fetchone()[0]
    payload = {
        "answer": "The partner agreed a late-delivery exception.",
        "citations": [
            {
                "source_id": src,
                "quote": "private exception terms",
                "title": "t",
                "effective_date": "2026-12-01",
                "finding": "late-delivery exception agreed",
            }
        ],
        "sources": [{"id": src, "title": "t", "storage_path": "x", "origin": "email"}],
    }
    out = redact_mail(db, payload)
    text = str(out)
    assert "private exception terms" not in text and "storage_path" not in text
    cite = out["citations"][0]
    assert cite["reference"] == {
        "system": "email",
        "date": "2026-12-01",
        "established": "late-delivery exception agreed",
    }
    assert out["answer"] == payload["answer"]


def test_brain_api_redacts_mail_on_every_json_route(db: Any, client: Any) -> None:
    from brain.mail_privacy import MailPrivacyMiddleware
    from brain.main import app

    assert any(m.cls is MailPrivacyMiddleware for m in app.user_middleware)


def test_email_thread_with_no_usable_copy_is_withheld(db: Any, storage: Any) -> None:
    from brain.intake import ingest

    _copy(db, BOX_A, "pa", EMP_A)
    mail_copies.record_failure(db, TENANT, BOX_A, kind="grant_lost", at=T0)
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
        "VALUES ('email', 'conv-1', 'kept', 2)"
    )
    db.commit()
    ingest.ingest_thread(db, "email", "conv-1", "t", T0)
    db.commit()
    source = db.execute(
        "SELECT source_id FROM cmap.intake_thread WHERE thread_key = 'conv-1'"
    ).fetchone()[0]
    assert source is None


def test_copy_path_screens_credentials_before_write(db: Any) -> None:
    from brain.intake.screen import contains_secret

    secret = "password: Hunter2-Synthetic-Only"
    if not contains_secret(secret, None):
        pytest.skip("screen rule does not flag this synthetic credential")
    item = _copy(db, BOX_A, "pa", EMP_A, body=secret)
    db.commit()
    body, drop = db.execute(
        "SELECT body_text, drop_reason FROM cmap.intake_item WHERE id = %s", (item,)
    ).fetchone()
    assert body == "" and drop == "secret"


@pytest.fixture
def departed_mailbox(db: Any, request: pytest.FixtureRequest) -> Any:
    if request.param:
        db.execute(
            "UPDATE public.employees SET disabled_at = now() WHERE id = %s", (EMP_B,)
        )
        db.commit()
    try:
        yield request.param
    finally:
        if request.param:
            db.rollback()
            db.execute(
                "UPDATE public.employees SET disabled_at = NULL WHERE id = %s", (EMP_B,)
            )
            db.commit()


@pytest.mark.parametrize("departed_mailbox", [False, True], indirect=True)
def test_one_time_reread_quarantines_only_unheld_recent_mail(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, departed_mailbox: bool
) -> None:
    from brain.intake import collect, ingest
    from brain.intake.graph_mail import Stats

    recent = datetime.now(UTC) - timedelta(days=1)
    for key, ext in (
        ("held", "<held@x>"),
        ("unheld", "<unheld@x>"),
        ("old", "<old@x>"),
        ("imported", "import-1"),  # imported mail: never read from a mailbox
    ):
        sent = recent if key != "old" else recent - timedelta(days=4000)
        raw = {} if key == "imported" else {"internetMessageId": ext}
        db.execute(
            "INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at, "
            "body_text, content_hash, raw) VALUES ('email', %s, %s, %s, %s, md5(%s), %s)",
            (ext, key, sent, f"legacy body {key}", key, Json(raw)),
        )
        db.execute(
            "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
            "VALUES ('email', %s, 'kept', 1)",
            (key,),
        )
        db.commit()
        ingest.ingest_thread(db, "email", key, "t", recent)
        db.commit()
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at, "
        "body_text, content_hash, raw) VALUES ('email', '<missing-sibling@x>', "
        "'held', %s, 'missing sibling', md5('missing sibling'), %s)",
        (recent, Json({"internetMessageId": "<missing-sibling@x>"})),
    )
    # A source can hold several thread rows; one with no items must not hide
    # a source whose other row keeps a live copy (#768 B1 fix).
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count, source_id) "
        "SELECT 'email', 'held-orphan', 'kept', 0, source_id FROM cmap.intake_thread "
        "WHERE origin = 'email' AND thread_key = 'held'"
    )
    db.execute("TRUNCATE cmap.intake_roster")
    db.execute(
        "INSERT INTO cmap.intake_roster (employee_id, email, display_name, origins) "
        "VALUES (%s, %s, 'x', '{email}')",
        (EMP_A, BOX_A),
    )
    if departed_mailbox:
        db.execute(
            "INSERT INTO cmap.intake_roster (employee_id, email, display_name, origins) "
            "VALUES (%s, %s, 'x', '{email}')",
            (EMP_B, BOX_B),
        )
    db.execute(
        "UPDATE cmap.connector_state SET status = 'healthy', backoff_until = NULL, "
        "cursor = '{}'::jsonb WHERE origin = 'email'"
    )
    db.commit()

    def fake_fetch(conn: Any, person: Any, since: datetime, **kw: Any) -> Any:
        # The provider read ran ahead in a worker thread and is handed over.
        assert kw["prefetched"][1] == ("threads", "present", Stats())
        mail_copies.record_occurrence(
            conn,
            tenant_id=TENANT,
            mailbox=BOX_A,
            provider_id="p-held",
            internet_id="<held@x>",
            thread_key="held",
            sender=None,
            subject=None,
            sent_at=recent,
            body_text="legacy body held",
            folder_id="inbox",
            allowed_employee_ids=[EMP_A],
            observed_at=recent,
        )
        return collect.PartitionResult()

    reads: list[str] = []

    def fake_read(
        mailbox: str, since: datetime, tracked: list, floor: Any = None
    ) -> Any:
        reads.append(mailbox)
        return ("threads", "present", Stats())

    monkeypatch.setattr(collect, "_fetch_mail", fake_fetch)
    monkeypatch.setattr(collect, "_read_mail", fake_read)
    report = collect.run_mail_reread()
    assert reads == [BOX_A]
    assert report["quarantined"] == (0 if departed_mailbox else 1)
    assert report["failed"] == 0
    scopes = dict(
        db.execute(
            "SELECT t.thread_key, s.visibility_scope FROM cmap.intake_thread t "
            "JOIN cmap.source s ON s.id = t.source_id WHERE t.origin = 'email'"
        ).fetchall()
    )
    scopes.pop("held-orphan", None)
    if departed_mailbox:
        assert report["quarantine"] == "skipped_unread_departed_mailbox"
        assert scopes["unheld"] != "quarantined"
    else:
        assert scopes["unheld"] == "quarantined"
    assert scopes["held"] != "quarantined" and scopes["old"] != "quarantined"
    assert scopes["imported"] != "quarantined"
    assert db.execute(
        "SELECT retracted_at IS NOT NULL FROM cmap.intake_item "
        "WHERE origin = 'email' AND external_id = '<missing-sibling@x>'"
    ).fetchone()[0] is (not departed_mailbox)
    # Resumable: a second run skips the finished mailbox and quarantines nothing new.
    again = collect.run_mail_reread()
    assert again["skipped_done"] == 1 and again["quarantined"] == 0


def test_reread_clears_false_withdrawal_but_never_erasure(db: Any) -> None:
    """Auditor regression: a withdrawn message still present at source is restored."""
    from brain.intake import collect

    src = db.execute(
        "INSERT INTO cmap.source (kind, title, original_filename, storage_path, sha256, bytes, "
        "origin) VALUES ('transcript', 't', 't.json', 'p', md5(random()::text), 1, 'email') "
        "RETURNING id"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count, source_id) "
        "VALUES ('email', 'conv-1', 'kept', 1, %s)",
        (src,),
    )
    false_item = _copy(db, BOX_A, "pa", EMP_A)
    erased = mail_copies.record_occurrence(
        db,
        tenant_id=TENANT,
        mailbox=BOX_A,
        provider_id="pe",
        internet_id="<e@x>",
        thread_key="conv-1",
        sender=None,
        subject=None,
        sent_at=T0,
        body_text="erased",
        folder_id="inbox",
        allowed_employee_ids=[EMP_A],
        observed_at=T0,
    )
    past = T0 - timedelta(days=1)
    db.execute(
        "UPDATE cmap.intake_item SET retracted_at = %s, suppress_recollect = true, "
        "withdrawal_reason = 'unknown_legacy' WHERE id = %s",
        (past, false_item),
    )
    db.execute(
        "UPDATE cmap.intake_item SET retracted_at = %s, suppress_recollect = true, "
        "withdrawal_reason = 'mandatory_erasure' WHERE id = %s",
        (past, erased),
    )
    db.commit()

    assert collect.restore_false_withdrawals(db) == 1
    db.commit()
    assert _active(db, false_item) and not _active(db, erased)
    queued = db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'intake_ingest' AND state = 'queued' "
        "AND payload->>'thread_prefix' = 'conv-1'"
    ).fetchone()[0]
    assert queued == 1


def test_evidence_restore_overrides_retracted_hash_for_only_message(
    db: Any, storage: Any
) -> None:
    from brain.intake import collect, ingest
    from brain.intake.retract import retract_intake_item

    item = _copy(db, BOX_A, "pa", EMP_A, body="only message in thread")
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
        "VALUES ('email', 'conv-1', 'kept', 1)"
    )
    db.commit()
    assert ingest.ingest_thread(db, "email", "conv-1", "t", T0)[0] == "created"
    db.commit()
    ext = db.execute(
        "SELECT external_id FROM cmap.intake_item WHERE id = %s", (item,)
    ).fetchone()[0]
    retract_intake_item(db, "email", ext)
    db.execute(
        "UPDATE cmap.intake_item SET withdrawal_reason = 'unknown_legacy' WHERE id = %s",
        (item,),
    )
    db.execute(
        "UPDATE cmap.mail_occurrence SET last_verified_at = now() + interval '1 minute' "
        "WHERE intake_item_id = %s",
        (item,),
    )
    db.commit()
    assert collect.restore_false_withdrawals(db) == 1
    db.commit()
    outcome, _ = ingest.ingest_thread(db, "email", "conv-1", "t", T0)
    db.commit()
    assert outcome == "versioned"
    live = db.execute(
        "SELECT s.retracted_at IS NULL FROM cmap.intake_thread t JOIN cmap.source s "
        "ON s.id = t.source_id WHERE t.thread_key = 'conv-1'"
    ).fetchone()[0]
    assert live


def test_mail_fetch_pages_graph_outside_any_transaction(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#1429 follow-up: provider paging never holds a transaction or the intake lock."""
    from psycopg.pq import TransactionStatus

    from brain.intake import collect, graph_mail

    seen: list[Any] = []

    def fake_reconcile(
        client: Any,
        mailbox: str,
        since: Any,
        stats: Any,
        baseline: Any,
        floor: Any = None,
        withdrawn: Any = frozenset(),
    ):
        seen.append(db.info.transaction_status)
        return [], set()

    monkeypatch.setattr(graph_mail, "reconcile_mailbox", fake_reconcile)
    monkeypatch.setattr("brain.graph_ms.graph_token", lambda: "t")
    person = collect.Person(EMP_A, BOX_A, "Synthetic", ["email"], 90, None, T0)
    collect._fetch_mail(db, person, T0)
    db.commit()
    assert seen == [TransactionStatus.IDLE]


def test_reread_adds_full_body_without_changing_identity(db: Any) -> None:
    """B2: a message stored before full-body capture gains it on re-read."""
    item = _copy(db, BOX_A, "pa", EMP_A)
    db.commit()
    before = db.execute(
        "SELECT content_hash, body_text FROM cmap.intake_item WHERE id = %s", (item,)
    ).fetchone()
    full = {"contentType": "text", "content": "plan\n\nFrom: x\nolder text"}
    mail_copies.record_occurrence(
        db,
        tenant_id=TENANT,
        mailbox=BOX_A,
        provider_id="pa",
        internet_id="<m1@example.test>",
        thread_key="conv-1",
        sender="s@example.test",
        subject="synthetic",
        sent_at=T0,
        body_text="plan",
        folder_id="inbox",
        allowed_employee_ids=[EMP_A],
        observed_at=T0,
        raw={"subject": "synthetic", "body": full},
    )
    db.commit()
    row = db.execute(
        "SELECT content_hash, body_text, raw->'body' FROM cmap.intake_item WHERE id = %s",
        (item,),
    ).fetchone()
    assert row[:2] == before
    assert row[2] == full
    # A blanked row never takes content back.
    db.execute(
        "UPDATE cmap.intake_item SET drop_reason = 'secret', raw = '{}' WHERE id = %s",
        (item,),
    )
    db.commit()
    mail_copies.record_occurrence(
        db,
        tenant_id=TENANT,
        mailbox=BOX_A,
        provider_id="pa",
        internet_id="<m1@example.test>",
        thread_key="conv-1",
        sender="s@example.test",
        subject="synthetic",
        sent_at=T0,
        body_text="plan",
        folder_id="inbox",
        allowed_employee_ids=[EMP_A],
        observed_at=T0,
        raw={"subject": "synthetic", "body": full},
    )
    db.commit()
    assert (
        db.execute(
            "SELECT raw FROM cmap.intake_item WHERE id = %s", (item,)
        ).fetchone()[0]
        == {}
    )


def test_reread_full_body_with_credential_is_never_stored(db: Any) -> None:
    """B2: the added full body passes the same credential screen as new mail."""
    item = _copy(db, BOX_A, "pa", EMP_A)
    db.commit()
    leak = {
        "contentType": "text",
        "content": "plan\n\npassword: Hunter2-Synthetic-Only",
    }
    mail_copies.record_occurrence(
        db,
        tenant_id=TENANT,
        mailbox=BOX_A,
        provider_id="pa",
        internet_id="<m1@example.test>",
        thread_key="conv-1",
        sender="s@example.test",
        subject="synthetic",
        sent_at=T0,
        body_text="plan",
        folder_id="inbox",
        allowed_employee_ids=[EMP_A],
        observed_at=T0,
        raw={"subject": "synthetic", "body": leak},
    )
    db.commit()
    raw = db.execute(
        "SELECT raw FROM cmap.intake_item WHERE id = %s", (item,)
    ).fetchone()[0]
    assert "Hunter2" not in str(raw)


def test_body_backfill_is_bounded_screened_and_resumable(db: Any) -> None:
    """B2: old mail gains its full body in checkpointed pages; hashes never move."""
    db.execute(
        "INSERT INTO cmap.connector_state (origin, cursor) VALUES ('email', '{}') "
        "ON CONFLICT (origin) DO UPDATE SET cursor = '{}'"
    )
    ids = []
    for n in range(3):
        ids.append(
            mail_copies.record_occurrence(
                db,
                tenant_id=TENANT,
                mailbox=BOX_A,
                provider_id=f"p{n}",
                internet_id=f"<m{n}@example.test>",
                thread_key="conv-1",
                sender="s@example.test",
                subject="synthetic",
                sent_at=T0,
                body_text=f"reply {n}",
                folder_id="inbox",
                allowed_employee_ids=[EMP_A],
                observed_at=T0,
            )
        )
    db.commit()
    hashes = dict(
        db.execute(
            "SELECT id::text, content_hash FROM cmap.intake_item WHERE id = ANY(%s::uuid[])",
            (ids,),
        ).fetchall()
    )

    def fetch(mailbox: str, pid: str) -> dict[str, Any]:
        n = pid[1:]
        tail = "password: Hunter2-Synthetic-Only" if n == "1" else "older text"
        return {
            "uniqueBody": {"content": f"reply {n}"},
            "body": {"contentType": "text", "content": f"reply {n}\n\nFrom: x\n{tail}"},
        }

    first = mail_copies.backfill_bodies(db, fetch, limit=1, page=1)
    assert first["checked"] == 1 and not first["done"]
    rest = mail_copies.backfill_bodies(db, fetch, limit=10, page=2)
    assert rest["checked"] == 2 and rest["done"]
    assert first["added"] + rest["added"] == 2
    assert first["screened"] + rest["screened"] == 1
    rows = db.execute(
        "SELECT id::text, content_hash, raw::text FROM cmap.intake_item "
        "WHERE id = ANY(%s::uuid[])",
        (ids,),
    ).fetchall()
    assert {r[0]: r[1] for r in rows} == hashes
    assert not any("Hunter2" in r[2] for r in rows)
    assert mail_copies.backfill_bodies(db, fetch)["checked"] == 0


def test_freshness_summary_uses_active_mail_roster(db: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only active mailboxes in the collector's tenant determine freshness."""
    monkeypatch.setenv("AZURE_TENANT_ID", "t1")
    db.execute("TRUNCATE cmap.intake_roster")
    db.execute(
        "INSERT INTO public.employees (id, disabled_at) "
        "VALUES ('00000000-0000-4000-8000-0000000000ff', now())"
    )
    db.execute(
        "INSERT INTO cmap.intake_roster (employee_id, email) VALUES "
        "(%s, 'a@x'), (%s, 'b@x'), "
        "('00000000-0000-4000-8000-0000000000ff', 'departed@x')",
        (EMP_A, EMP_B),
    )
    now = datetime.now(UTC)
    rows = [
        ("t1", "a@x", "fresh", now - timedelta(minutes=10)),
        ("t1", "b@x", "denied", None),
        ("t1", "departed@x", "stale", now - timedelta(days=1)),
        ("t1", "unrostered@x", "stale", now - timedelta(days=1)),
        ("other", "a@x", "stale", now - timedelta(days=1)),
    ]
    for tenant, box, state, at in rows:
        db.execute(
            "INSERT INTO cmap.mailbox_freshness (tenant_id, mailbox, state, last_verified_at) "
            "VALUES (%s, %s, %s, %s)",
            (tenant, box, state, at),
        )
    summary = mail_copies.mail_freshness_summary(db)
    assert summary["behind"] is False
    assert summary["behind_since"] is None
    assert "@" not in str(summary)
    yesterday = now - timedelta(days=1)
    mail_copies.mark_verified(db, "t1", "a@x", yesterday)
    summary = mail_copies.mail_freshness_summary(db)
    assert summary["behind"] is True
    assert summary["behind_since"] == yesterday.isoformat()

    db.execute(
        "INSERT INTO cmap.intake_roster (employee_id, email) "
        "VALUES ('00000000-0000-4000-8000-0000000000fe', 'new@x')"
    )
    assert mail_copies.mail_freshness_summary(db) == mail_copies.UNKNOWN_FRESHNESS


def test_freshness_failure_never_breaks_a_response(monkeypatch: pytest.MonkeyPatch) -> None:
    """C2: a failed freshness lookup shows mail as behind instead of erroring."""
    import brain.db

    def broken(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("pool exhausted")

    monkeypatch.setattr(brain.db, "get_pool", broken)
    assert mail_copies.safe_mail_freshness() == {
        "checked_through": None,
        "behind": True,
        "behind_since": None,
    }


def test_catch_up_floor_is_anchored_to_first_backfill() -> None:
    """#768 B1: mail the first backfill missed never ages out of the catch-up."""
    from datetime import UTC, datetime, timedelta

    from brain.intake import collect

    done = datetime(2026, 12, 2, 5, 18, tzinfo=UTC)
    person = collect.Person(EMP_A, BOX_A, "Synthetic", ["email"], 90, done, done)
    assert collect._catch_up_floor(person) == done - timedelta(days=90)
    fresh = collect.Person(EMP_A, BOX_A, "Synthetic", ["email"], 90, None, done)
    floor = collect._catch_up_floor(fresh)
    assert abs(floor - (datetime.now(UTC) - timedelta(days=90))) < timedelta(minutes=1)


def test_unreferenced_conflict_and_folder_removal_preserve_communities_and_rights_version(
    db: Any,
) -> None:
    source_a = _source(db, "unrelated A")
    source_b = _source(db, "unrelated B")
    community_a = _community(db, "A", [source_a])
    community_b = _community(db, "B", [source_b])

    before_conflict = mail_copies.current_map_rights_versions(db)
    item = _mail_item(db, provider_id="conflict-a", thread_key="conflict")
    mail_copies.record_occurrence(
        db,
        tenant_id=TENANT,
        mailbox=BOX_B,
        provider_id="conflict-b",
        internet_id="<conflict-a@example.test>",
        thread_key="conflict",
        sender="s@example.test",
        subject="synthetic",
        sent_at=T0,
        body_text="different body",
        folder_id="inbox",
        allowed_employee_ids=[EMP_B],
        observed_at=T0,
    )
    assert db.execute(
        "SELECT restricted_review FROM cmap.intake_item WHERE id = %s", (item,)
    ).fetchone()[0]
    after_conflict = mail_copies.current_map_rights_versions(db)
    assert after_conflict == before_conflict
    assert db.execute(
        "SELECT report_md, content_hash FROM cmap.community WHERE id = ANY(%s::uuid[]) "
        "ORDER BY title",
        ([community_a, community_b],),
    ).fetchall() == [("# A report", "A"), ("# B report", "B")]

    surviving = _mail_item(db, provider_id="survive-a", thread_key="survive")
    mail_copies.record_occurrence(
        db,
        tenant_id=TENANT,
        mailbox=BOX_B,
        provider_id="survive-b",
        internet_id="<survive-a@example.test>",
        thread_key="survive",
        sender="s@example.test",
        subject="synthetic",
        sent_at=T0,
        body_text="plan",
        folder_id="inbox",
        allowed_employee_ids=[EMP_B],
        observed_at=T0,
    )
    before_surviving_removal = mail_copies.current_map_rights_versions(db)
    mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "survive-a", reason="folder_removal", evidence={}
    )
    assert mail_copies.usable_copies(db, surviving) == [BOX_B]
    assert mail_copies.current_map_rights_versions(db) == before_surviving_removal

    non_map_source = _source(db, "non-map mail linked", map_eligible=False)
    non_map_item = _mail_item(db, provider_id="non-map-a", thread_key="non-map")
    _link_thread_source(db, "non-map", non_map_source)
    mail_copies.record_occurrence(
        db,
        tenant_id=TENANT,
        mailbox=BOX_B,
        provider_id="non-map-b",
        internet_id="<non-map-a@example.test>",
        thread_key="non-map",
        sender="s@example.test",
        subject="synthetic",
        sent_at=T0,
        body_text="plan",
        folder_id="inbox",
        allowed_employee_ids=[EMP_B],
        observed_at=T0,
    )
    before_non_map = mail_copies.current_map_rights_versions(db)
    mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "non-map-a", reason="folder_removal", evidence={}
    )
    assert mail_copies.usable_copies(db, non_map_item) == [BOX_B]
    assert mail_copies.current_map_rights_versions(db) == before_non_map
    mail_copies.remove_occurrence(
        db, TENANT, BOX_B, "non-map-b", reason="folder_removal", evidence={}
    )
    after_non_map = mail_copies.current_map_rights_versions(db)
    assert after_non_map == (before_non_map[0] + 1, before_non_map[1], before_non_map[2])
    assert db.execute(
        "SELECT report_md, content_hash FROM cmap.community WHERE id = ANY(%s::uuid[]) "
        "ORDER BY title",
        ([community_a, community_b],),
    ).fetchall() == [("# A report", "A"), ("# B report", "B")]


def test_last_copy_map_eligible_removal_invalidates_only_affected_and_legacy_communities(
    db: Any,
) -> None:
    source_a = _source(db, "mail A")
    source_b = _source(db, "mail B")
    community_a = _community(db, "A", [source_a])
    community_b = _community(db, "B", [source_b])
    legacy = _community(db, "legacy", None)
    _mail_item(db, provider_id="map-a", thread_key="map-a")
    _link_thread_source(db, "map-a", source_a)
    before = mail_copies.current_map_rights_versions(db)

    mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "map-a", reason="folder_removal", evidence={}
    )
    after = mail_copies.current_map_rights_versions(db)
    assert after == (before[0] + 1, before[1] + 1, before[2])
    rows = {
        str(row[0]): row[1:]
        for row in db.execute(
            "SELECT id, report_md, content_hash, incomplete FROM cmap.community "
            "WHERE id = ANY(%s::uuid[])",
            ([community_a, community_b, legacy],),
        ).fetchall()
    }
    assert rows[community_a] == (None, None, True)
    assert rows[legacy] == (None, None, True)
    assert rows[community_b] == ("# B report", "B", False)


def test_require_current_map_report_inputs_allows_unrelated_but_rejects_affected_or_global(
    db: Any,
) -> None:
    source_a = _source(db, "mail A")
    source_b = _source(db, "mail B")
    _mail_item(db, provider_id="map-a", thread_key="map-a")
    _link_thread_source(db, "map-a", source_a)
    start = mail_copies.current_map_rights_versions(db)
    mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "map-a", reason="folder_removal", evidence={}
    )

    mail_copies.require_current_map_report_inputs(db, start, source_ids=[source_b])
    with pytest.raises(
        RuntimeError, match="mail permissions changed during report generation"
    ):
        mail_copies.require_current_map_report_inputs(db, start, source_ids=[source_a])
    with pytest.raises(
        RuntimeError, match="mail permissions changed during report generation"
    ):
        mail_copies.require_current_map_report_inputs(db, start, source_ids=None)

    mail_copies.invalidate_reports(db)
    with pytest.raises(
        RuntimeError, match="mail permissions changed during report generation"
    ):
        mail_copies.require_current_map_report_inputs(db, start, source_ids=[source_b])


def test_withdrawing_routine_mail_clears_the_reports_that_rest_on_it(db: Any) -> None:
    """#1894: a report may show a disagreement between two routine emails."""
    older = _source(db, "routine, first version", map_eligible=False)
    newer = _source(db, "routine, second version", map_eligible=False)
    other = _source(db, "unrelated")
    db.execute(
        "INSERT INTO cmap.source_version "
        "(source_id, supersedes_source_id, origin, decided_at) "
        "VALUES (%s, %s, 'intake_update', now())",
        (newer, older),
    )
    resting = _community(db, "Resting", [older, other])
    unrelated = _community(db, "Unrelated", [other])
    _mail_item(db, provider_id="routine-a", thread_key="routine")
    _link_thread_source(db, "routine", newer)
    start = mail_copies.current_map_rights_versions(db)
    mail_copies.require_current_map_report_inputs(db, start, source_ids=[older, other])

    mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "routine-a", reason="folder_removal", evidence={}
    )

    # A build that read it before the withdrawal cannot publish it either.
    with pytest.raises(mail_copies.ReportInputsWithdrawn):
        mail_copies.require_current_map_report_inputs(db, start, source_ids=[older])
    mail_copies.require_current_map_report_inputs(db, start, source_ids=[other])
    texts = dict(
        db.execute(
            "SELECT id::text, report_md FROM cmap.community WHERE id = ANY(%s::uuid[])",
            ([resting, unrelated],),
        ).fetchall()
    )
    assert texts == {str(resting): None, str(unrelated): "# Unrelated report"}


@pytest.mark.parametrize("change", ["retracted_at = now()", "visibility_scope = 'restricted'"])
def test_a_routine_source_must_still_be_live_and_visible(db: Any, change: str) -> None:
    source = _source(db, "routine", map_eligible=False)
    start = mail_copies.current_map_rights_versions(db)
    mail_copies.require_current_map_report_inputs(db, start, source_ids=[source])
    db.execute(f"UPDATE cmap.source SET {change} WHERE id = %s", (source,))
    with pytest.raises(mail_copies.ReportInputsWithdrawn):
        mail_copies.require_current_map_report_inputs(db, start, source_ids=[source])


def _read_and_moved(db: Any) -> tuple[str, str, tuple[int, int, int]]:
    """A conversation's source a report read, its message, and the versions then."""
    source = _source(db, "mail still open")
    item = _mail_item(db, provider_id="moved", thread_key="moved")
    _link_thread_source(db, "moved", source)
    return source, item, mail_copies.current_map_rights_versions(db)


def test_a_moved_number_alone_does_not_refuse_a_report(db: Any) -> None:
    """#1921: ordinary mail changes threw away reports on sources still open."""
    source, item, start = _read_and_moved(db)
    mail_copies.invalidate_items_sources(db, [item])
    assert mail_copies.current_map_rights_versions(db)[1] > start[1]
    mail_copies.require_current_map_report_inputs(db, start, source_ids=[source])


def test_a_source_closed_during_the_run_refuses_the_report(db: Any) -> None:
    source, _item, start = _read_and_moved(db)
    close_private_paper(db, source)
    with pytest.raises(mail_copies.ReportInputsWithdrawn):
        mail_copies.require_current_map_report_inputs(db, start, source_ids=[source])


def test_a_source_cut_during_the_run_refuses_the_report(db: Any) -> None:
    source, _item, start = _read_and_moved(db)
    ingest._withdraw_uncut(db, "email", "moved", None)
    with pytest.raises(mail_copies.ReportInputsWithdrawn):
        mail_copies.require_current_map_report_inputs(db, start, source_ids=[source])


def test_a_source_narrowed_to_some_people_refuses_the_report(db: Any) -> None:
    source, _item, start = _read_and_moved(db)
    _set_visibility(db, source, "restricted", [EMP_A], "narrowed", False)
    with pytest.raises(mail_copies.ReportInputsWithdrawn):
        mail_copies.require_current_map_report_inputs(db, start, source_ids=[source])


def test_a_closed_source_asked_about_is_refused_once_it_changes(db: Any) -> None:
    source, item, _start = _read_and_moved(db)
    close_private_paper(db, source)
    start = mail_copies.current_map_rights_versions(db)
    mail_copies.require_current_map_report_inputs(
        db, start, source_ids=[source], cleared=[source]
    )
    mail_copies.invalidate_items_sources(db, [item])
    with pytest.raises(mail_copies.ReportInputsWithdrawn):
        mail_copies.require_current_map_report_inputs(
            db, start, source_ids=[source], cleared=[source]
        )


def test_reread_unheld_without_sources_does_not_wipe_communities(db: Any) -> None:
    source = _source(db, "unrelated")
    community = _community(db, "Company", [source])
    item = _mail_item(db, provider_id="pending", thread_key="pending")
    before = mail_copies.current_map_rights_versions(db)

    assert mail_copies.invalidate_items_sources(db, [item], explicit_revocation=False) is False
    assert mail_copies.current_map_rights_versions(db) == before
    assert db.execute(
        "SELECT report_md, content_hash, incomplete FROM cmap.community WHERE id = %s",
        (community,),
    ).fetchone() == ("# Company report", "Company", False)


def test_superseded_source_version_community_is_invalidated_on_last_copy_loss(
    db: Any,
) -> None:
    source_v1 = _source(db, "mail v1")
    source_v2 = _source(db, "mail v2")
    unrelated = _source(db, "unrelated")
    db.execute(
        "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, decided_at) "
        "VALUES (%s::uuid, %s::uuid, 'intake_update', now())",
        (source_v2, source_v1),
    )
    comm_v1 = _community(db, "V1", [source_v1])
    comm_other = _community(db, "Other", [unrelated])
    _mail_item(db, provider_id="ver-a", thread_key="ver-thread")
    _link_thread_source(db, "ver-thread", source_v2)

    mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "ver-a", reason="folder_removal", evidence={}
    )
    rows = {
        str(row[0]): row[1:]
        for row in db.execute(
            "SELECT id, report_md, content_hash, incomplete FROM cmap.community "
            "WHERE id = ANY(%s::uuid[])",
            ([comm_v1, comm_other],),
        ).fetchall()
    }
    assert rows[comm_v1] == (None, None, True)
    assert rows[comm_other] == ("# Other report", "Other", False)


def test_withdrawal_spares_threads_that_only_look_alike(db: Any) -> None:
    """#2030: a look-alike guess joined 1,176 threads to three withdrawn messages."""
    from brain.intake.reopen import reopen_on_change

    item = _copy(db, BOX_A, "pa", EMP_A)
    current, previous, lookalike = (_source(db, t) for t in ("current", "previous", "other"))
    _link_thread_source(db, "conv-1", current)
    _link_thread_source(db, "conv-2", lookalike)
    db.execute(
        "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin, decided_at) "
        "VALUES (%s, %s, 'intake_update', now()), (%s, %s, 'auto_similarity', NULL)",
        (current, previous, current, lookalike),
    )
    assert {s for s, *_ in mail_copies._item_sources(db, [item])} == {current, previous}
    reopen_on_change(db, "email", "conv-1")
    digest = "SELECT input_digest FROM cmap.intake_thread WHERE thread_key = 'conv-1'"
    before = db.execute(digest).fetchone()

    mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "pa", reason="folder_removal", evidence={"verified": True}
    )
    hidden = {
        r[0]
        for r in db.execute(
            "SELECT id::text FROM cmap.source WHERE retracted_at IS NOT NULL"
        ).fetchall()
    }
    assert hidden == {current, previous}
    # #1529: a verdict judged on the withdrawn message can no longer publish.
    assert db.execute(digest).fetchone() != before


@pytest.mark.parametrize("recorded_copy", [True, False])
def test_reread_rebuilds_wrongly_quarantined_mail(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, recorded_copy: bool
) -> None:
    """#1514: the queued rebuild really makes the hidden mail usable again."""
    from brain.config import get_settings
    from brain.intake import collect, ingest
    from brain.intake.retract import quarantine_or_revoke_source

    monkeypatch.setenv("BRAIN_INTAKE_MAX_USD", "5")
    get_settings.cache_clear()
    if recorded_copy:
        _copy(db, BOX_A, "pa", EMP_A)
    else:
        db.execute(
            "INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at, "
            "body_text, content_hash, raw) VALUES ('email', '<old@x>', 'conv-1', "
            "%s, 'older mail', md5('older mail'), %s)",
            (T0, Json({"internetMessageId": "<old@x>"})),
        )
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
        "VALUES ('email', 'conv-1', 'kept', 1)"
    )
    assert ingest.ingest_thread(db, "email", "conv-1", "t", T0)[0] == "created"
    current = "SELECT source_id::text FROM cmap.intake_thread WHERE thread_key = 'conv-1'"
    old_source = db.execute(current).fetchone()[0]
    quarantine_or_revoke_source(db, old_source, "b1_no_mailbox_copy")
    db.execute("DELETE FROM cmap.job WHERE kind = 'intake_ingest'")

    floor = T0 - timedelta(days=1)
    if not recorded_copy:
        # Inside the reread window a missing copy is evidence; before it, none.
        assert collect.requeue_wrongly_quarantined(db, floor) == 0
        floor = T0 + timedelta(days=1)
    assert collect.requeue_wrongly_quarantined(db, floor) == 1
    assert collect.requeue_wrongly_quarantined(db, floor) == 0
    payload = db.execute(
        "SELECT payload FROM cmap.job WHERE kind = 'intake_ingest'"
    ).fetchone()[0]
    db.commit()
    ingest.handle_intake_ingest({"payload": payload})
    get_settings.cache_clear()

    new_source, retracted_at = db.execute(
        "SELECT s.id::text, s.retracted_at FROM cmap.intake_thread t "
        "JOIN cmap.source s ON s.id = t.source_id WHERE t.thread_key = 'conv-1'"
    ).fetchone()
    assert new_source != old_source and retracted_at is None


def test_rebuild_restores_only_threads_hidden_by_a_look_alike(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2030: bring back what the guess hid; a real withdrawal stays withdrawn."""
    from brain.config import get_settings
    from brain.intake import collect, ingest

    monkeypatch.setenv("BRAIN_INTAKE_MAX_USD", "5")
    get_settings.cache_clear()
    sources = {}
    held = ("private", "withdrawn-before", "denied")
    for key in ("withdrawn", "bystander", "unlinked", *held):
        _mail_item(db, provider_id=key, thread_key=key, body=f"plan {key}")
        db.execute(
            "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
            "VALUES ('email', %s, 'kept', 1)",
            (key,),
        )
        assert ingest.ingest_thread(db, "email", key, key, T0)[0] == "created"
        sources[key] = db.execute(
            "SELECT source_id::text FROM cmap.intake_thread WHERE thread_key = %s", (key,)
        ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin) VALUES "
        "(%s, %s, 'auto_similarity'), (%s, %s, 'auto_similarity')",
        (sources["withdrawn"], sources["bystander"], sources["bystander"], sources["withdrawn"]),
    )
    for key in held:
        db.execute(
            "INSERT INTO cmap.source_version (source_id, supersedes_source_id, origin) "
            "VALUES (%s, %s, 'auto_similarity')",
            (sources["withdrawn"], sources[key]),
        )
        # A second live message, so only the held one can exclude the thread.
        _mail_item(db, provider_id=f"{key}-2", thread_key=key, body=f"reply {key}")
    db.execute(
        "UPDATE cmap.intake_item SET restricted_review = true WHERE external_id = "
        "(SELECT min(external_id) FROM cmap.intake_item WHERE thread_key = 'private')"
    )
    db.execute(
        "UPDATE cmap.intake_item SET retracted_at = %s WHERE external_id = "
        "(SELECT min(external_id) FROM cmap.intake_item WHERE thread_key = 'withdrawn-before')",
        (T0 - timedelta(days=1),),
    )
    # Denied since: the only copies are in a mailbox the Brain may no longer use.
    db.execute(
        "UPDATE cmap.mail_occurrence SET mailbox = 'gone@popcre.com' WHERE intake_item_id IN "
        "(SELECT id FROM cmap.intake_item WHERE thread_key = 'denied')"
    )
    db.execute(
        "INSERT INTO cmap.mailbox_freshness (tenant_id, mailbox, state) "
        "VALUES (%s, 'gone@popcre.com', 'denied')",
        (TENANT,),
    )
    # What the old code did in one transaction.
    db.execute("UPDATE cmap.source SET retracted_at = %s WHERE origin = 'email'", (T0,))
    db.execute(
        "UPDATE cmap.intake_item SET retracted_at = %s, suppress_recollect = true "
        "WHERE thread_key = 'withdrawn'",
        (T0,),
    )
    db.execute("DELETE FROM cmap.job")
    db.commit()

    collect.handle_intake_collect({"payload": {"mode": "rebuild_lookalike_retractions"}})
    payloads = db.execute(
        "SELECT payload FROM cmap.job WHERE kind = 'intake_ingest' "
        "ORDER BY payload->>'thread_prefix'"
    ).fetchall()
    db.commit()
    assert [p["thread_prefix"] for (p,) in payloads] == ["bystander", "denied"]
    assert collect.rebuild_lookalike_retractions(db) == {"sources": 0, "queued": 0}
    db.commit()
    for (payload,) in payloads:
        ingest.handle_intake_ingest({"payload": payload})
    get_settings.cache_clear()
    live = db.execute(
        "SELECT t.thread_key, s.visibility_scope, s.map_eligible FROM cmap.intake_thread t "
        "JOIN cmap.source s ON s.id = t.source_id WHERE s.retracted_at IS NULL ORDER BY 1"
    ).fetchall()
    assert live == [("bystander", "workspace", True), ("denied", "quarantined", False)]


@pytest.mark.parametrize("case", [
    "withdrawn", "erased", "first_held", "twin_held", "twin_denied", "twin_no_copy"
])
def test_withdrawing_one_of_two_identical_conversations_keeps_the_other(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """#2030: identical text is one source; only the withdrawn conversation goes."""
    from brain.config import get_settings
    from brain.intake import ingest
    from brain.intake.retract import retract_intake_item

    monkeypatch.setenv("BRAIN_INTAKE_MAX_USD", "5")
    get_settings.cache_clear()
    for key in ("first", "twin"):
        _mail_item(db, provider_id=key, thread_key=key, body="same plan")
        db.execute(
            "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
            "VALUES ('email', %s, 'kept', 1)",
            (key,),
        )
        ingest.ingest_thread(db, "email", key, "t", T0)
    shared = db.execute("SELECT DISTINCT source_id::text FROM cmap.intake_thread").fetchall()
    assert len(shared) == 1
    db.execute("DELETE FROM cmap.job")
    if case == "erased":
        db.execute(
            "UPDATE cmap.intake_item SET withdrawal_reason = 'mandatory_erasure' "
            "WHERE thread_key = 'first'"
        )
    elif case == "twin_no_copy":
        db.execute(
            "DELETE FROM cmap.mail_occurrence WHERE intake_item_id IN "
            "(SELECT id FROM cmap.intake_item WHERE thread_key = 'twin')"
        )
    elif case == "first_held":
        db.execute(
            "UPDATE cmap.intake_item SET restricted_review = true WHERE thread_key = 'first'"
        )
    elif case == "twin_held":
        db.execute(
            "UPDATE cmap.intake_item SET restricted_review = true WHERE thread_key = 'twin'"
        )
    elif case == "twin_denied":
        db.execute(
            "UPDATE cmap.mail_occurrence SET mailbox = 'gone@popcre.com' WHERE intake_item_id "
            "IN (SELECT id FROM cmap.intake_item WHERE thread_key = 'twin')"
        )
        db.execute(
            "INSERT INTO cmap.mailbox_freshness (tenant_id, mailbox, state) "
            "VALUES (%s, 'gone@popcre.com', 'denied')",
            (TENANT,),
        )
    first = db.execute(
        "SELECT external_id FROM cmap.intake_item WHERE thread_key = 'first'"
    ).fetchone()[0]

    assert retract_intake_item(db, "email", first)
    payloads = db.execute("SELECT payload FROM cmap.job WHERE kind = 'intake_ingest'").fetchall()
    db.commit()
    assert [p["thread_prefix"] for (p,) in payloads] == (
        [] if case in ("erased", "twin_held") else ["twin"]
    )
    for payload in [p for (p,) in payloads] or [{"origin": "email", "thread_prefix": "twin"}]:
        ingest.handle_intake_ingest({"payload": payload})
    get_settings.cache_clear()
    live = db.execute(
        "SELECT t.thread_key FROM cmap.intake_thread t JOIN cmap.source s ON s.id = t.source_id "
        "WHERE s.retracted_at IS NULL AND s.visibility_scope <> 'quarantined'"
    ).fetchall()
    assert live == ([("twin",)] if case == "withdrawn" else [])
    assert db.execute(
        "SELECT retracted_at IS NOT NULL FROM cmap.source WHERE id = %s", shared[0]
    ).fetchone() == (True,)
    if case != "withdrawn":
        return

    # The rebuild has its own source, is stable, and goes when its own mail does.
    rebuilt = "SELECT source_id::text FROM cmap.intake_thread WHERE thread_key = 'twin'"
    new_source = db.execute(rebuilt).fetchone()
    assert new_source != shared[0]
    assert ingest.ingest_thread(db, "email", "twin", "t", T0) == ("unchanged", 0)
    assert db.execute(rebuilt).fetchone() == new_source
    db.execute("DELETE FROM cmap.job")
    twin = db.execute(
        "SELECT external_id FROM cmap.intake_item WHERE thread_key = 'twin'"
    ).fetchone()[0]
    assert retract_intake_item(db, "email", twin)
    assert db.execute(
        "SELECT count(*) FROM cmap.job WHERE kind = 'intake_ingest'"
    ).fetchone() == (0,)
    for key in ("first", "twin"):
        assert ingest.ingest_thread(db, "email", key, "t", T0) == ("empty", 0)
    assert db.execute(
        "SELECT count(*) FROM cmap.source WHERE retracted_at IS NULL"
    ).fetchone() == (0,)


@pytest.mark.parametrize("order", [("b", "c"), ("c", "b")])
@pytest.mark.parametrize("case", ["denied", "erased"])
def test_three_identical_conversations_keep_their_own_permission(
    db: Any, storage: Any, case: str, order: tuple[str, str]
) -> None:
    """#2232: a denied or erased twin neither returns nor decides for the third."""
    from brain.intake import ingest
    from brain.intake.retract import retract_intake_item

    items = {}
    for key in ("a", "b", "c"):
        items[key] = _mail_item(db, provider_id=key, thread_key=key, body="same plan")
        db.execute(
            "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
            "VALUES ('email', %s, 'kept', 1)",
            (key,),
        )
        ingest.ingest_thread(db, "email", key, "t", T0)
    db.commit()
    external = db.execute(
        "SELECT external_id FROM cmap.intake_item WHERE thread_key = 'a'"
    ).fetchone()[0]
    assert retract_intake_item(db, "email", external)
    db.commit()  # the erasure below gets a later time
    if case == "erased":
        mail_copies.remove_occurrence(
            db, TENANT, BOX_A, "b", reason="mandatory_erasure", evidence={}
        )
    else:
        db.execute(
            "UPDATE cmap.mail_occurrence SET mailbox = 'gone@popcre.com' "
            "WHERE intake_item_id = %s",
            (items["b"],),
        )
        db.execute(
            "INSERT INTO cmap.mailbox_freshness (tenant_id, mailbox, state) "
            "VALUES (%s, 'gone@popcre.com', 'denied')",
            (TENANT,),
        )
    for key in order:
        ingest.ingest_thread(db, "email", key, "t", T0)
    usable = db.execute(
        "SELECT t.thread_key FROM cmap.intake_thread t JOIN cmap.source s ON s.id = t.source_id "
        "WHERE s.retracted_at IS NULL AND s.visibility_scope <> 'quarantined'"
    ).fetchall()
    assert usable == ([("c",)] if case == "denied" else [])


@pytest.mark.parametrize("case", ["rebuilt_first", "withdrawn_first", "copy_returns"])
def test_erasure_reaches_identical_conversations_in_any_order(
    db: Any, storage: Any, case: str
) -> None:
    """#2330: erased text neither stays in a rebuilt twin nor returns with its mail."""
    from brain.intake import ingest

    def usable() -> list[str]:
        return [
            r[0]
            for r in db.execute(
                "SELECT t.thread_key FROM cmap.intake_thread t "
                "JOIN cmap.source s ON s.id = t.source_id WHERE s.retracted_at IS NULL "
                "AND s.visibility_scope <> 'quarantined' ORDER BY 1"
            ).fetchall()
        ]

    def add(key: str, body: str) -> None:
        _mail_item(db, provider_id=key, thread_key=key, body=body)
        db.execute(
            "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
            "VALUES ('email', %s, 'kept', 1)",
            (key,),
        )
        ingest.ingest_thread(db, "email", key, "t", T0)

    for key in ("a", "b", "c"):
        add(key, "same plan")
    add("other", "another plan")
    db.commit()

    def drop(key: str, reason: str) -> None:
        mail_copies.remove_occurrence(db, TENANT, BOX_A, key, reason=reason, evidence={})
        db.commit()  # each withdrawal gets its own time

    drop("a", "folder_removal")
    if case != "copy_returns":
        for key in ("b", "c"):
            assert ingest.ingest_thread(db, "email", key, "t", T0)[0] == "versioned"
        db.commit()
        assert usable() == ["b", "c", "other"]
    if case == "withdrawn_first":  # already withdrawn when the erasure comes
        drop("b", "folder_removal")
        assert usable() == ["c", "other"]
    twin = db.execute(
        "SELECT source_id::text FROM cmap.intake_thread WHERE thread_key = 'c'"
    ).fetchone()[0]
    report = _community(db, "twin", [twin])
    drop("b", "mandatory_erasure")
    assert usable() == ["other"]
    if case != "copy_returns":  # there the twin was never rebuilt
        assert db.execute(
            "SELECT report_md FROM cmap.community WHERE id = %s", (report,)
        ).fetchone() == (None,)
    # The first conversation's own copy is found again.
    _mail_item(db, provider_id="a", thread_key="a", body="same plan")
    for key in ("a", "b", "c", "other"):
        ingest.ingest_thread(db, "email", key, "t", T0)
    assert usable() == ["other"]


def _ingested(db: Any, pid: str, key: str, body: str) -> None:
    from brain.intake import ingest

    _mail_item(db, provider_id=pid, thread_key=key, body=body)
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
        "VALUES ('email', %s, 'kept', 1) ON CONFLICT DO NOTHING",
        (key,),
    )
    ingest.ingest_thread(db, "email", key, "t", T0)
    db.commit()


def _usable_texts(db: Any, storage: Any, key: str) -> list[str]:
    row = db.execute(
        "SELECT s.storage_path FROM cmap.intake_thread t JOIN cmap.source s "
        "ON s.id = t.source_id AND s.retracted_at IS NULL WHERE t.thread_key = %s",
        (key,),
    ).fetchone()
    if row is None:
        return []
    data = json.loads(storage.download(row[0]))
    return [t["text"] for t in (data["turns"] if isinstance(data, dict) else data)]


@pytest.mark.parametrize("reply", ["before", "after"])
def test_erasure_takes_only_the_same_message_from_a_twin(
    db: Any, storage: Any, reply: str
) -> None:
    """#2371: a later reply neither brings erased text back nor is lost with it."""
    from brain.intake import ingest

    _ingested(db, "b1", "b", "same plan")
    _ingested(db, "c1", "c", "same plan")
    if reply == "before":
        _ingested(db, "c2", "c", "own reply")
        assert sorted(_usable_texts(db, storage, "c")) == ["own reply", "same plan"]
    mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "b1", reason="mandatory_erasure", evidence={}
    )
    db.commit()
    if reply == "after":
        assert ingest.ingest_thread(db, "email", "c", "t", T0) == ("empty", 0)
        _ingested(db, "c2", "c", "own reply")
    # The mailbox shows the erased text again.
    _ingested(db, "c1", "c", "same plan")
    assert _usable_texts(db, storage, "b") == []
    assert _usable_texts(db, storage, "c") == ["own reply"]


def test_erasure_reaches_an_imported_twin(db: Any, storage: Any) -> None:
    """#2371: imported mail has no sender address and no mailbox copy."""
    from brain.intake import ingest

    _ingested(db, "b1", "b", "same plan")
    _ingested(db, "c1", "c", "same plan")
    db.execute("UPDATE cmap.intake_item SET author_ref = NULL WHERE thread_key = 'c'")
    db.execute(
        "DELETE FROM cmap.mail_occurrence WHERE intake_item_id IN "
        "(SELECT id FROM cmap.intake_item WHERE thread_key = 'c')"
    )
    _ingested(db, "c2", "c", "own reply")
    mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "b1", reason="mandatory_erasure", evidence={}
    )
    ingest.ingest_thread(db, "email", "c", "t", T0)
    assert _usable_texts(db, storage, "c") == ["own reply"]


def test_erasure_spares_a_former_twin_without_the_text(db: Any, storage: Any) -> None:
    """#2371: its other mail stays usable, untouched."""
    from brain.intake import ingest

    _ingested(db, "b1", "b", "same plan")
    _ingested(db, "c1", "c", "same plan")
    _ingested(db, "c2", "c", "own reply")
    mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "c1", reason="folder_removal", evidence={}
    )
    db.commit()
    assert ingest.ingest_thread(db, "email", "c", "t", T0)[0] == "versioned"
    assert _usable_texts(db, storage, "c") == ["own reply"]
    mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "b1", reason="mandatory_erasure", evidence={}
    )
    assert _usable_texts(db, storage, "c") == ["own reply"]


@pytest.mark.parametrize("held", ["denied", "quarantined", "admin_deleted"])
def test_withdrawing_a_message_never_brings_back_a_held_thread(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch, held: str
) -> None:
    """#1529: the reopen on withdrawal cannot make a held conversation usable."""
    from brain.config import get_settings
    from brain.intake import ingest
    from brain.intake.retract import (
        quarantine_or_revoke_source,
        retract_intake_item,
        retract_or_delete_source_data,
    )

    monkeypatch.setenv("BRAIN_INTAKE_MAX_USD", "5")
    get_settings.cache_clear()
    for provider_id in ("p1", "p2"):
        _mail_item(db, provider_id=provider_id, thread_key="held", body=f"plan {provider_id}")
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
        "VALUES ('email', 'held', 'kept', 2)"
    )
    assert ingest.ingest_thread(db, "email", "held", "t", T0)[0] == "created"
    source_id = db.execute("SELECT id::text FROM cmap.source").fetchone()[0]
    if held == "admin_deleted":
        retract_or_delete_source_data(db, [source_id], hard_delete=True)
    else:
        db.execute(
            "INSERT INTO cmap.mailbox_freshness (tenant_id, mailbox, state) "
            "VALUES (%s, %s, 'denied') ON CONFLICT (tenant_id, mailbox) "
            "DO UPDATE SET state = 'denied'",
            (TENANT, BOX_A),
        )
        if held == "quarantined":
            quarantine_or_revoke_source(db, source_id, "no_usable_mail_copy")
    db.execute("DELETE FROM cmap.job")
    first = db.execute("SELECT min(external_id) FROM cmap.intake_item").fetchone()[0]

    retract_intake_item(db, "email", first)
    payloads = db.execute("SELECT payload FROM cmap.job WHERE kind = 'intake_ingest'").fetchall()
    assert bool(payloads) is (held != "admin_deleted")
    db.commit()
    for (payload,) in payloads:
        ingest.handle_intake_ingest({"payload": payload})
    get_settings.cache_clear()
    assert db.execute(
        "SELECT count(*) FROM cmap.source WHERE retracted_at IS NULL "
        "AND visibility_scope <> 'quarantined'"
    ).fetchone() == (0,)


@pytest.mark.parametrize("start", ["fresh", "denied"])
@pytest.mark.parametrize("path", ["plain", "removals", "reread"])
def test_mail_left_for_the_next_run_keeps_the_mailbox_incomplete(
    db: Any, monkeypatch: pytest.MonkeyPatch, start: str, path: str
) -> None:
    """#2056: no path reports a mailbox with unread catch-up mail as complete."""
    from brain.intake import collect
    from brain.intake.graph_mail import Stats

    monkeypatch.setenv("AZURE_TENANT_ID", TENANT)
    _copy(db, BOX_A, "pa", EMP_A)
    mail_copies.mark_verified(db, TENANT, BOX_A, T0)
    if start == "denied":
        mail_copies.record_failure(db, TENANT, BOX_A, kind="grant_lost", at=T0)
    db.commit()
    person = collect.Person(EMP_A, BOX_A, "Synthetic", ["email"], 90, None, T0)
    removed = [(BOX_A, "pa", "<m1@example.test>")] if path == "removals" else []

    def run(skipped: dict[str, int]) -> dict[str, Any]:
        result = ([], set(), Stats(skipped=skipped, removed=list(removed)))
        monkeypatch.setattr(collect, "_read_mail", lambda *_: result)
        prefetched = (
            (collect._mail_baseline(db, BOX_A), result) if path == "reread" else None
        )
        collect._fetch_mail(db, person, T0, prefetched=prefetched)
        db.commit()
        return mail_copies.freshness(db, TENANT, BOX_A)

    unfinished = run({"catch_up_deferred": 1})
    assert unfinished["last_verified_at"] == T0
    if start == "denied":
        assert unfinished["state"] == "denied"
    else:
        assert (unfinished["state"], unfinished["safe_reason"]) == (
            "incomplete",
            "incomplete_page",
        )
    full = run({})
    assert full["state"] == "fresh" and full["last_verified_at"] > T0


def test_reread_withdraws_nothing_while_mail_is_left_unread(
    db: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2072: mail the re-read put off must not look absent from the mailbox."""
    from brain.intake import collect
    from brain.intake.graph_mail import Stats

    monkeypatch.setenv("AZURE_TENANT_ID", TENANT)
    recent = datetime.now(UTC) - timedelta(days=1)
    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at, body_text, "
        "content_hash, raw) VALUES ('email', '<late@x>', 'late', %s, 'late', md5('late'), %s)",
        (recent, Json({"internetMessageId": "<late@x>"})),
    )
    db.execute("TRUNCATE cmap.intake_roster")
    db.execute(
        "INSERT INTO cmap.intake_roster (employee_id, email, display_name, origins) "
        "VALUES (%s, %s, 'x', '{email}')",
        (EMP_A, BOX_A),
    )
    db.execute(
        "UPDATE cmap.connector_state SET status = 'healthy', backoff_until = NULL, "
        "cursor = '{}'::jsonb WHERE origin = 'email'"
    )
    db.commit()
    unread = ([], set(), Stats(skipped={"catch_up_deferred": 1}))
    monkeypatch.setattr(collect, "_read_mail", lambda *_: unread)
    with pytest.raises(RuntimeError, match="incomplete"):
        collect.run_mail_reread()
    assert db.execute(
        "SELECT cursor->'b1_reread_done' FROM cmap.connector_state WHERE origin = 'email'"
    ).fetchone() == ([],)
    assert db.execute(
        "SELECT retracted_at FROM cmap.intake_item WHERE external_id = '<late@x>'"
    ).fetchone() == (None,)
    assert mail_copies.freshness(db, TENANT, BOX_A)["state"] == "incomplete"


@pytest.mark.parametrize("path", ["message", "admin_deleted"])
def test_a_withdrawal_without_a_reason_is_marked_at_once(
    db: Any, storage: Any, path: str
) -> None:
    """#2104: a restart used to add this marker; now the withdrawal does."""
    from brain.intake.retract import retract_intake_item, retract_or_delete_source_data

    _mail_item(db, provider_id="p1", thread_key="no-reason", body="plan")
    if path == "message":
        ext = db.execute("SELECT external_id FROM cmap.intake_item").fetchone()[0]
        assert retract_intake_item(db, "email", ext)
    else:
        source_id = _source(db, "no reason")
        _link_thread_source(db, "no-reason", source_id)
        retract_or_delete_source_data(db, [source_id], hard_delete=True)
    assert db.execute(
        "SELECT withdrawal_reason FROM cmap.intake_item WHERE retracted_at IS NOT NULL"
    ).fetchall() == [("unknown_legacy",)]


def test_erasure_spares_the_same_words_sent_another_time(db: Any, storage: Any) -> None:
    """#2408: a later "Approved" from the same sender is another message."""
    from brain.intake import ingest

    _ingested(db, "b1", "b", "Approved")
    _ingested(db, "c1", "c", "Approved")
    _ingested(db, "c2", "c", "Approved")
    db.execute(
        "UPDATE cmap.intake_item SET sent_at = sent_at + interval '1 day' WHERE id IN ("
        "SELECT intake_item_id FROM cmap.mail_occurrence WHERE provider_id = 'c2')"
    )
    db.commit()
    mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "b1", reason="mandatory_erasure", evidence={}
    )
    ingest.ingest_thread(db, "email", "c", "t", T0)
    assert _usable_texts(db, storage, "c") == ["Approved"]


@pytest.mark.parametrize("key", ["b", "c"])
def test_erased_text_does_not_return_in_a_quote(db: Any, storage: Any, key: str) -> None:
    """#2408: a reply quotes the erased email, in its own conversation or a twin's."""
    from psycopg.types.json import Json

    from brain.intake import ingest

    secret = "the withheld launch plan for the northern region"
    _ingested(db, "b1", "b", secret)
    _ingested(db, "c1", "c", secret)
    _ingested(db, "r1", key, "own reply")
    quoted = f"own reply\n\nFrom: someone@example.test\nSent: Monday\n\n{secret}"
    db.execute(
        "UPDATE cmap.intake_item SET raw = raw || %s::jsonb WHERE id IN ("
        "SELECT intake_item_id FROM cmap.mail_occurrence WHERE provider_id = 'r1')",
        (Json({"uniqueBody": {"content": "own reply"}, "body": {"content": quoted}}),),
    )
    db.commit()
    mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "b1", reason="mandatory_erasure", evidence={}
    )
    ingest.ingest_thread(db, "email", key, "t", T0)
    texts = _usable_texts(db, storage, key)
    assert texts == ["own reply"]
    # Nor may the model that sorts new mail read it.
    from brain.intake.gate import _load_gate_candidates

    db.execute("UPDATE cmap.intake_thread SET verdict = 'pending'")
    (waiting,) = _load_gate_candidates(db, origin="email", thread_prefix=key)
    assert "withheld" not in str([i["body_text"] for i in waiting["items"]])


def test_a_large_group_of_identical_mail_is_erased(db: Any, storage: Any) -> None:
    """#2408: one step per message, never one call inside another."""
    import sys

    for n in range(40):
        _ingested(db, f"g{n}", f"g{n}", "same plan")
    depth = 0
    frame: Any = sys._getframe()
    while frame:
        depth, frame = depth + 1, frame.f_back
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(depth + 90)
    try:
        mail_copies.remove_occurrence(
            db, TENANT, BOX_A, "g0", reason="mandatory_erasure", evidence={}
        )
    finally:
        sys.setrecursionlimit(limit)
    assert db.execute(
        "SELECT count(*) FROM cmap.intake_item WHERE withdrawal_reason = 'mandatory_erasure'"
    ).fetchone() == (40,)


def test_an_erasure_and_a_password_in_one_conversation(
    db: Any, storage: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2408 with #2407: the stored reply loses the password but keeps its history."""
    from brain.intake import ingest, passwords

    value = "Kite" + "!2041x"  # invented

    def chat(_stage: str, messages: list[dict[str, Any]], *_a: Any, **_k: Any) -> dict[str, Any]:
        lines = messages[0]["content"].split("<<<\n")[1].splitlines()
        found = [
            {"line": int(line[1:].split("]")[0]), "value": value}
            for line in lines
            if line.startswith("[") and value in line
        ]
        return {"choices": [{"message": {"content": json.dumps({"secrets": found})}}]}

    passwords._ask.cache_clear()
    monkeypatch.setattr(passwords, "stage_model", lambda *_a: "test-model")
    monkeypatch.setattr(passwords, "stage_chat", chat)
    erased = "the withheld launch plan for the northern region"
    own = f"the mailbox password\n{value}"
    _ingested(db, "b1", "b", erased)
    _ingested(db, "r1", "b", own)
    quoted = f"{own}\n\nFrom: someone@example.test\nSent: Monday\n\n{erased}"
    db.execute(
        "UPDATE cmap.intake_item SET raw = raw || %s::jsonb WHERE id IN ("
        "SELECT intake_item_id FROM cmap.mail_occurrence WHERE provider_id = 'r1')",
        (Json({"uniqueBody": {"content": own}, "body": {"content": quoted}}),),
    )
    db.commit()
    mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "b1", reason="mandatory_erasure", evidence={}
    )
    ingest.ingest_thread(db, "email", "b", "t", T0)
    cut = own.replace(value, passwords.PASSWORD_REMOVED)
    assert _usable_texts(db, storage, "b") == [cut]
    stored = db.execute(
        "SELECT raw->'body'->>'content' FROM cmap.intake_item WHERE id IN ("
        "SELECT intake_item_id FROM cmap.mail_occurrence WHERE provider_id = 'r1')"
    ).fetchone()[0]
    assert stored == quoted.replace(value, passwords.PASSWORD_REMOVED)
