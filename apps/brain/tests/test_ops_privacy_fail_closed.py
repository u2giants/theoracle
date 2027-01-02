"""Exercise final serialization and the SQL visibility policy against PostgreSQL."""

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient
from test_ops_isolation import ops_db as ops_db
from test_ops_isolation import ops_dsn as ops_dsn

from brain import db as brain_db
from brain.intake import mail_copies
from brain.mail_privacy import MailPrivacyMiddleware, redact_mail
from ops.db import connect
from ops.intake_adapter import Message, ingest_message, revoke_occurrence
from ops.privacy import EvidenceWithheld, current_ops_rights_version


def test_unknown_id_raw_mail_and_midflight_revocation(
    ops_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        brain_db,
        "get_pool",
        lambda: SimpleNamespace(connection=lambda: connect(ops_dsn)),
    )
    monkeypatch.setattr(mail_copies, "current_rights_version", lambda conn: 0)
    with connect(ops_dsn) as conn:
        evidence_id = ingest_message(
            conn,
            Message(
                "mail", uuid4().hex, "Private synthetic body", "copy scope", "copy"
            ),
        )
        span_id = conn.execute(
            "SELECT id FROM ops.evidence_span WHERE evidence_id = %s", (evidence_id,)
        ).fetchone()[0]

    def endpoint(request: Any) -> JSONResponse:
        if request.path_params["case"] == "revoke":
            with connect(ops_dsn) as conn:
                assert revoke_occurrence(conn, evidence_id, "copy scope", "copy")
        return JSONResponse(
            {
                "answer": "A derived finding",
                "provider_payload": {"sender_email": "specimen@example.invalid"},
                "ops_citations": [
                    {
                        "evidence_span_id": 2**63 - 1
                        if request.path_params["case"] == "unknown"
                        else span_id,
                        "origin": "mail",
                        "quote": "Private synthetic body",
                        "sender_email": "specimen@example.invalid",
                        "nested": {"payload": "private attachment"},
                    }
                ],
            }
        )

    app = Starlette(routes=[Route("/{case}", endpoint)])
    app.add_middleware(MailPrivacyMiddleware)
    try:
        with TestClient(app) as client:
            unknown = client.get("/unknown")
            assert unknown.status_code == 503
            assert "derived finding" not in unknown.text
            mail = client.get("/raw")
            assert mail.status_code == 200
            assert mail.json() == {
                "answer": "A derived finding",
                "ops_citations": [
                    {"evidence_id": evidence_id, "origin": "mail", "raw_withheld": True}
                ],
            }
            revoked = client.get("/revoke")
            assert revoked.status_code == 503
            assert "derived finding" not in revoked.text
    finally:
        with connect(ops_dsn) as conn:
            conn.execute("DELETE FROM ops.evidence_item WHERE id = %s", (evidence_id,))


def test_restricted_clickup_doc_and_acl_change(ops_db: Any) -> None:
    allowed = uuid4()
    item = ingest_message(
        ops_db,
        Message(
            "clickup_doc_restricted",
            uuid4().hex,
            "Fixture text",
            "test channel",
            "doc",
            allowed_employee_ids=(allowed,),
        ),
    )
    payload = {"ops_evidence": {"evidence_id": item, "quote": "Fixture text"}}
    old_version = current_ops_rights_version(ops_db)
    assert redact_mail(ops_db, payload, employee_id=allowed) == payload
    with pytest.raises(EvidenceWithheld):
        redact_mail(ops_db, payload, employee_id=uuid4())
    with ops_db.transaction(force_rollback=True):
        ops_db.execute("SET LOCAL ROLE oracle_ops")
        assert (
            ops_db.execute(
                "SELECT id FROM ops.evidence_item WHERE id = %s", (item,)
            ).fetchone()
            is None
        )
        ops_db.execute(
            "SELECT set_config('ops.employee_id', %s, true)", (str(allowed),)
        )
        assert ops_db.execute(
            "SELECT id FROM ops.evidence_item WHERE id = %s", (item,)
        ).fetchone() == (item,)
    ops_db.execute(
        "UPDATE ops.evidence_item SET allowed_employee_ids = %s WHERE id = %s",
        ([allowed, uuid4()], item),
    )
    with pytest.raises(EvidenceWithheld, match="rights changed"):
        redact_mail(
            ops_db, payload, employee_id=allowed, expected_rights_version=old_version
        )


@pytest.mark.parametrize(
    "origin",
    [
        "mail",
        "teams_chat",
        "teams_file",
        "clickup_private_task",
        "clickup_private_file",
    ],
)
def test_private_evidence_usable_but_title_never_displayed(
    ops_db: Any, origin: str
) -> None:
    item = ingest_message(
        ops_db, Message(origin, uuid4().hex, "Synthetic", "scope", "copy")
    )
    assert redact_mail(
        ops_db,
        {"evidence_id": item, "title": "Private task title", "origin": origin},
        employee_id=uuid4(),
    ) == {"evidence_id": item, "origin": origin, "raw_withheld": True}
    assert revoke_occurrence(ops_db, item, "scope", "copy")
    with pytest.raises(EvidenceWithheld):
        redact_mail(ops_db, {"evidence_id": item, "title": "Private task title"})


@pytest.mark.parametrize(
    "reference", [True, None, -1, 2**63, "unknown", {"quote": "unbound"}]
)
def test_malformed_citation_is_withheld(ops_db: Any, reference: Any) -> None:
    with pytest.raises(EvidenceWithheld):
        redact_mail(ops_db, {"answer": "derived", "ops_citations": [reference]})


@pytest.mark.parametrize("origin", ["clickup_doc_restricted", "uploaded_file_restricted"])
def test_restricted_copy_revocation_and_repeat_intake(ops_db: Any, origin: str) -> None:
    old, current = uuid4(), uuid4()
    external = uuid4().hex
    item = ingest_message(
        ops_db, Message(origin, external, "First", "scope", "a", allowed_employee_ids=(old,))
    )
    for copy in ("a", "b"):
        assert ingest_message(
            ops_db, Message(origin, external, "Second", "scope", copy, allowed_employee_ids=(current,))
        ) == item
    payload = {"evidence_id": item, "quote": "Second"}
    with pytest.raises(EvidenceWithheld):
        redact_mail(ops_db, payload, employee_id=old)
    assert revoke_occurrence(ops_db, item, "scope", "a")
    assert redact_mail(ops_db, payload, employee_id=current) == payload
    assert revoke_occurrence(ops_db, item, "scope", "b")
    assert ops_db.execute(
        "SELECT usable_for_reasoning, raw_display_allowed FROM ops.evidence_access(%s, %s)",
        (item, current),
    ).fetchone() == (False, False)


def test_nested_private_reference_drops_provider_metadata() -> None:
    from ops.privacy import Access, _screen

    screened, private = _screen(
        {
            "result": {"finding": "Derived", "citations": [{"evidence_id": 1}]},
            "provider_payload": {"sender_email": "sender@example.invalid"},
            "extra": [{"body_text": "private body"}],
        },
        {(False, 1): Access(1, False)},
    )
    assert private
    assert screened == {
        "result": {"finding": "Derived", "citations": [{"evidence_id": 1, "raw_withheld": True}]}
    }
