"""B1 release gates (plan_oracle_evidence_refactor.md §9, §10; issue #768).

Written before the implementation: these fail until ``brain.intake.mail_copies``
exists. No release of B1 while any of them fails.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from brain.intake import mail_copies  # fails until B1 lands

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


def test_two_copies_are_one_logical_message(db: Any) -> None:
    a = _copy(db, BOX_A, "pa", EMP_A)
    b = _copy(db, BOX_B, "pb", EMP_B)
    db.commit()
    assert a == b
    assert set(mail_copies.readers(db, a)) == {EMP_A, EMP_B}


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
    assert mail_copies.readers(db, item) == [EMP_B]
    assert mail_copies.current_rights_version(db) > before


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
    assert mail_copies.readers(db, item) == []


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
    assert mail_copies.readers(db, item) == [EMP_A]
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
    assert mail_copies.readers(db, item) == [EMP_B]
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


def test_private_exception_absent_from_shared_results(db: Any) -> None:
    """Stale-read: a result built before narrowing is rejected at publication."""
    _copy(db, BOX_A, "pa", EMP_A, body="private exception")
    built_at = mail_copies.current_rights_version(db)
    mail_copies.remove_occurrence(
        db, TENANT, BOX_A, "pa", reason="permission_loss", evidence={"probe": 403}
    )
    db.commit()
    assert not mail_copies.result_publishable(db, built_at)


def test_new_email_thread_is_restricted_to_copy_holders(db: Any, storage: Any) -> None:
    from brain.intake import ingest

    _copy(db, BOX_A, "pa", EMP_A)
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
        "VALUES ('email', 'conv-1', 'kept', 1)"
    )
    db.commit()
    outcome, _ = ingest.ingest_thread(db, "email", "conv-1", "t", T0)
    db.commit()
    assert outcome == "created"
    scope, allowed = db.execute(
        "SELECT s.visibility_scope, s.allowed_employee_ids::text[] FROM cmap.intake_thread t "
        "JOIN cmap.source s ON s.id = t.source_id WHERE t.thread_key = 'conv-1'"
    ).fetchone()
    assert scope == "restricted" and allowed == [EMP_A]


def test_email_thread_without_authorized_reader_is_quarantined(
    db: Any, storage: Any
) -> None:
    from brain.intake import ingest

    db.execute(
        "INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at, body_text, "
        "content_hash) VALUES ('email', '<legacy@x>', 'conv-2', %s, 'legacy body', 'h')",
        (T0,),
    )
    db.execute(
        "INSERT INTO cmap.intake_thread (origin, thread_key, verdict, item_count) "
        "VALUES ('email', 'conv-2', 'kept', 1)"
    )
    db.commit()
    ingest.ingest_thread(db, "email", "conv-2", "t", T0)
    db.commit()
    scope = db.execute(
        "SELECT s.visibility_scope FROM cmap.intake_thread t JOIN cmap.source s "
        "ON s.id = t.source_id WHERE t.thread_key = 'conv-2'"
    ).fetchone()[0]
    assert scope == "quarantined"
