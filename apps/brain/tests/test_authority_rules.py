"""#768 Step 3.2 gate: concept-level authority rules and flow lifecycle states.

Synthetic data only.
"""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from graph_sql_seed import _entity, _mention, _relation
from psycopg.errors import UniqueViolation
from test_flat import _seed_text

from brain.answer import answer as answer_mod
from brain.api import authority as authority_api
from brain.graph import sql_read as project_mod
from brain.scoring import (
    authority_multiplier,
    effective_authority_multiplier,
)


def _rule(db: Any, scope_kind: str, scope_key: str, **fields: Any) -> None:
    db.execute(
        "INSERT INTO cmap.authority_rule (scope_kind, scope_key, authoritative_origin, "
        "authoritative_system, authoritative_role, weight_multiplier, active) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (
            scope_kind,
            scope_key,
            fields.get("origin"),
            fields.get("system"),
            fields.get("role"),
            fields.get("multiplier", 4.0),
            fields.get("active", True),
        ),
    )
    db.commit()


def test_effective_authority_multiplier_is_pure_and_bounded() -> None:
    rule = {"authoritative_origin": "clickup", "weight_multiplier": 6.0}
    weak = {"authoritative_role": "ideal_policy", "weight_multiplier": 2.0}
    assert effective_authority_multiplier("standard", "email", None, [rule]) == 1.0
    assert effective_authority_multiplier("standard", "ClickUp", None, [rule]) == 6.0
    # Rules do not stack: the strongest satisfied rule applies.
    assert (
        effective_authority_multiplier(
            "standard", "clickup", "ideal_policy", [rule, weak]
        )
        == 6.0
    )
    # On top of the 043 tier multiplier.
    assert (
        effective_authority_multiplier("authoritative", "clickup", None, [rule])
        == authority_multiplier("authoritative") * 6.0
    )
    assert (
        effective_authority_multiplier(
            "standard", "clickup", None, [{**rule, "active": False}]
        )
        == 1.0
    )


@pytest.mark.parametrize(
    ("origin", "kind", "expected"),
    [(None, "pdf", 4.0), (None, "transcript", 1.0), ("clickup", "text", 1.0)],
)
def test_document_rule_requires_upload_origin_fallback(
    origin: str | None, kind: str, expected: float
) -> None:
    rule = {"authoritative_origin": "document", "weight_multiplier": 4.0}
    assert (
        effective_authority_multiplier(
            "standard", origin, None, [rule], source_kind=kind
        )
        == expected
    )
    rule.update(scope_kind="concept", scope_key="sample status")
    assert (
        project_mod._rule_boost(
            [rule],
            {"sample": ("Concept", "sample status", set())},
            "sample",
            "other",
            "standard",
            origin,
            None,
            kind,
        )
        == expected
    )


@pytest.mark.parametrize(
    ("scope_kind", "scope_key", "question", "expected"),
    [
        ("concept", "SAMPLE   status", "Sample status", ["b", "a"]),
        ("entity_type", "Concept", None, ["b", "a"]),
        ("concept", "Unrelated", "Sample status", ["a", "b"]),
    ],
)
def test_unrouted_chunk_selection_applies_authority_rules(
    monkeypatch: pytest.MonkeyPatch,
    scope_kind: str,
    scope_key: str,
    question: str | None,
    expected: list[str],
) -> None:
    chunk_fields = (None, "Sample status", False, None, None, None, "full")
    rows = [
        # Trailing column: cosine distance (equal, so the tie breaks on id).
        ("a", "email", "email", *chunk_fields, "email", "text", 0, 0.1),
        ("b", "pdf", "pdf", *chunk_fields, None, "pdf", 0, 0.1),
    ]
    rule = (
        "rule",
        scope_kind,
        scope_key,
        "document",
        None,
        None,
        4.0,
        "",
        True,
        None,
        None,
    )
    results = iter(
        [
            Mock(**{"fetchone.return_value": None}),  # no rules index yet (#1920)
            Mock(**{"fetchall.return_value": []}),
            Mock(**{"fetchall.return_value": []}),  # #768 C1-BR business-rules arm
            Mock(**{"fetchall.return_value": rows}),
            Mock(**{"fetchone.return_value": ("cmap.authority_rule",)}),
            Mock(**{"fetchall.return_value": [rule]}),
        ]
    )
    conn = Mock()
    conn.transaction.return_value = nullcontext()
    conn.execute.side_effect = lambda sql, *_: (
        Mock() if sql.startswith("SET LOCAL") else next(results)
    )
    monkeypatch.setattr(
        answer_mod,
        "get_pool",
        lambda: SimpleNamespace(connection=lambda: nullcontext(conn)),
    )
    monkeypatch.setattr(answer_mod, "_lexical_arms", lambda *_, **__: ([], []))
    monkeypatch.setattr(answer_mod, "_named_document_hits", lambda *_, **__: [])
    monkeypatch.setattr(answer_mod, "_configure_hnsw_scan", lambda _conn: None)
    chunks = answer_mod._select_chunks(
        [1.0],
        [],
        question=question,
        nodes=[{"type": "Concept", "name": "Sample status"}],
    )
    assert [chunk["id"] for chunk in chunks] == expected


def test_rule_designated_operational_record_outranks_process_email() -> None:
    """#768: a rule-designated ``rag_only`` system of record ranks in the process tier."""

    def hit(chunk_id: str, origin: str, rag_only: bool) -> dict[str, Any]:
        return {
            "id": chunk_id,
            "source_id": chunk_id,
            "origin": origin,
            "source_role": None,
            "kind": "text",
            "authority_tier": "standard",
            "effective_date": None,
            "rag_only": rag_only,
        }

    def fused(rules: list[dict[str, Any]]) -> list[str]:
        # The email is the better lexical match; the ERP record and a
        # non-designated operational email come after it.
        lexical_hits = [
            hit("email", "email", False),
            hit("erp", "order_history", True),
            hit("ops-mail", "email", True),
        ]
        return [item["id"] for item in answer_mod._fuse([], lexical_hits, rules)]

    erp_rule = {
        "scope_kind": "concept",
        "scope_key": "sales order",
        "authoritative_origin": "order_history",
        "weight_multiplier": 8.0,
        "active": True,
    }
    assert fused([]) == ["email", "erp", "ops-mail"]
    # The rule lets the ERP record compete inside the process tier and win;
    # undesignated operational records still rank after every process hit.
    assert fused([erp_rule]) == ["erp", "email", "ops-mail"]
    assert fused([{**erp_rule, "active": False}]) == ["email", "erp", "ops-mail"]
    # DesignFlow rules name the connector origins that sources actually carry.
    plm_rule = {**erp_rule, "authoritative_origin": "designflow_plm"}
    lexical_hits = [hit("email", "email", False), hit("plm", "designflow_plm", True)]
    assert [item["id"] for item in answer_mod._fuse([], lexical_hits, [plm_rule])] == [
        "plm",
        "email",
    ]


@pytest.mark.parametrize("edit", [False, True])
@pytest.mark.parametrize("existing", [True, False])
def test_duplicate_authority_writes_return_conflict(
    monkeypatch: pytest.MonkeyPatch, edit: bool, existing: bool
) -> None:
    conn = Mock()
    conn.execute.side_effect = [
        Mock(),
        Mock(
            **{
                "fetchall.return_value": [("other", "Sample\tstatus")]
                if existing
                else []
            }
        ),
        UniqueViolation(),
    ]
    monkeypatch.setattr(
        authority_api,
        "get_pool",
        lambda: SimpleNamespace(connection=lambda: nullcontext(conn)),
    )
    body = authority_api.RuleBody(
        scope_kind="concept", scope_key="sample status", authoritative_origin="document"
    )
    user = SimpleNamespace(employee_id=None)
    with pytest.raises(HTTPException) as error:
        if edit:
            authority_api.edit_rule("00000000-0000-0000-0000-000000000001", body, user)
        else:
            authority_api.add_rule(body, user)
    assert error.value.status_code == 409
    assert conn.execute.call_count == (2 if existing else 3)


def test_concept_authority_rule_boosts_designated_origin(db: Any) -> None:
    """A concept rule trusting ClickUp boosts ClickUp evidence over email evidence."""
    email_src = _seed_text(db, "The sample status is approved.", "auth-email")
    clickup_src = _seed_text(db, "The sample status is pending.", "auth-clickup")
    db.execute("UPDATE cmap.source SET origin = 'email' WHERE id = %s", (email_src,))
    db.execute(
        "UPDATE cmap.source SET origin = 'clickup' WHERE id = %s", (clickup_src,)
    )
    db.commit()
    status = _entity(db, "Concept", "Sample status")
    approved = _entity(db, "Artifact", "Approved")
    pending = _entity(db, "Artifact", "Pending")
    _relation(
        db,
        email_src,
        _mention(db, email_src, "Concept", "sample status", status),
        _mention(db, email_src, "Artifact", "approved", approved),
        "APPLIES_TO",
        "email says approved",
    )
    _relation(
        db,
        clickup_src,
        _mention(db, clickup_src, "Concept", "sample status", status),
        _mention(db, clickup_src, "Artifact", "pending", pending),
        "APPLIES_TO",
        "clickup says pending",
    )

    def scores() -> dict[str, float]:
        return {
            edge["descriptions"][0]: edge["score"]
            for edge in project_mod._load_edges(db)
        }

    before = scores()
    assert before["email says approved"] == before["clickup says pending"]
    _rule(db, "concept", "Sample Status", system="clickup", multiplier=5.0)
    after = scores()
    assert after["clickup says pending"] == round(before["clickup says pending"] * 5, 4)
    assert after["email says approved"] == before["email says approved"]
    db.execute("UPDATE cmap.source SET origin = NULL WHERE id = %s", (clickup_src,))
    db.execute("UPDATE cmap.authority_rule SET authoritative_system = 'document'")
    db.commit()
    assert scores() == after


def test_deprecated_flow_excluded_unless_history_question(db: Any) -> None:
    """Deprecated/superseded flows leave current answers; history keeps them, labelled."""
    titles = {
        "active": "Current intake",
        "deprecated": "Old intake",
        "superseded": "Replaced intake",
        "provisional": "Draft intake",
    }
    for state, title in titles.items():
        process = _entity(db, "Process", title)
        db.execute(
            "INSERT INTO cmap.process_flow (process_entity_id, title, sources, "
            "lifecycle_state) VALUES (%s, %s, '{}', %s)",
            (process, title, state),
        )
    db.commit()
    current = "\n".join(answer_mod._flow_items(None))
    assert "Current intake" in current and "Draft intake" in current
    assert "Old intake" not in current and "Replaced intake" not in current
    history = "\n".join(answer_mod._flow_items(None, include_history=True))
    assert "[DEPRECATED FLOW] FLOW Old intake" in history
    assert "[SUPERSEDED FLOW] FLOW Replaced intake" in history
    assert answer_mod.is_history_question("How did intake used to work?")


def test_authority_rule_crud_and_lifecycle_patch(
    db: Any, client: Any, admin_headers: dict[str, str]
) -> None:
    body = {
        "scope_kind": "entity_type",
        "scope_key": "System",
        "authoritative_origin": "document",
        "weight_multiplier": 3.0,
        "rationale": "synthetic",
    }
    created = client.post("/authority-rules", json=body, headers=admin_headers)
    assert created.status_code == 200, created.text
    rule_id = created.json()["id"]
    assert (
        client.post(
            "/authority-rules",
            json={**body, "scope_key": " SYSTEM "},
            headers=admin_headers,
        ).status_code
        == 409
    )
    bad = {**body, "scope_key": "Other", "authoritative_origin": None}
    assert (
        client.post("/authority-rules", json=bad, headers=admin_headers).status_code
        == 400
    )
    too_big = {**body, "scope_key": "Other", "weight_multiplier": 50}
    assert (
        client.post("/authority-rules", json=too_big, headers=admin_headers).status_code
        == 422
    )
    edited = client.put(
        f"/authority-rules/{rule_id}",
        json={**body, "weight_multiplier": 7.0},
        headers=admin_headers,
    )
    assert edited.json()["weight_multiplier"] == 7.0
    listed = client.get("/authority-rules", headers=admin_headers).json()["rules"]
    assert [r["id"] for r in listed] == [rule_id]
    assert client.delete(
        f"/authority-rules/{rule_id}", headers=admin_headers
    ).json() == {"deleted": rule_id}
    assert (
        client.delete(f"/authority-rules/{rule_id}", headers=admin_headers).status_code
        == 404
    )

    process = _entity(db, "Process", "Flow to retire")
    flow_id = str(
        db.execute(
            "INSERT INTO cmap.process_flow (process_entity_id, title, sources) "
            "VALUES (%s, 'Flow to retire', '{}') RETURNING id",
            (process,),
        ).fetchone()[0]
    )
    db.commit()
    patched = client.patch(
        f"/flows/{flow_id}/lifecycle",
        json={"lifecycle_state": "deprecated"},
        headers=admin_headers,
    )
    assert patched.json() == {"id": flow_id, "lifecycle_state": "deprecated"}
    assert (
        client.patch(
            f"/flows/{flow_id}/lifecycle",
            json={"lifecycle_state": "gone"},
            headers=admin_headers,
        ).status_code
        == 422
    )
