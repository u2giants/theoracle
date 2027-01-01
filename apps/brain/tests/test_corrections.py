"""Corrections that stick (repair plan G1, issue #520).

A human correction is keyed by content — never a row id — so it survives a
full re-read re-creating every entity under new ids (plan Phase A drift note).
The named gate is the three done-when tests below: a rejected relation is gone
after a graph rebuild, a correction survives a full re-read, and an edit
replaces the fact in answers. No test calls a real model.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from conftest import fake_embeddings
from graph_sql_seed import _entity, _mention, _relation
from test_answer import _direction
from test_flat import _seed_text
from test_resolve import _fake, _unit
from test_resolve import _mention as _unresolved_mention

from brain.api import entities
from brain.config import get_settings
from brain.corrections import (
    entity_key,
    record_correction,
    relation_key,
)
from brain.db import get_pool, release_entity_write_lock, try_entity_write_lock
from brain.embed import vector_literal
from brain.graph import sql_read as project_mod
from brain.resolve.resolve import run_resolve

PERFORMS_KEY = relation_key(
    "Jessica Smith", "Person", "PERFORMS", "approval step", "Step"
)
CAUSES_KEY = relation_key(
    "Jessica Smith", "Person", "CAUSES", "the sign-off stall", "Issue"
)


def _seed_map(db: Any, tag: str) -> dict[str, Any]:
    """One source naming Jessica, the approval step and the stall it causes.

    Every call inserts the same names under new row ids — the state a full
    re-read leaves behind — so content keys match across calls while ids do not.
    """
    source = _seed_text(db, "The Licensing Manager reviews the package.", tag)
    jessica = _entity(db, "Person", "Jessica Smith", description="Licensing manager.")
    step = _entity(db, "Step", "approval step")
    issue = _entity(db, "Issue", "the sign-off stall", description="A bottleneck.")
    j_m = _mention(db, source, "Person", "Jessica Smith", jessica)
    s_m = _mention(db, source, "Step", "approval step", step)
    i_m = _mention(db, source, "Issue", "the sign-off stall", issue)
    quote = "The Licensing Manager reviews the package."
    _relation(
        db,
        source,
        j_m,
        s_m,
        "PERFORMS",
        "Jessica reviews the package",
        stance="policy",
        quote=quote,
    )
    _relation(
        db,
        source,
        j_m,
        i_m,
        "CAUSES",
        "Jessica's step is the stall",
        stance="report",
        quote=quote,
    )
    return {
        "source": source,
        "entities": {jessica, step, issue},
    }


def _write(
    db: Any,
    *,
    target_kind: str,
    target_key: str,
    action: str,
    payload: dict[str, Any] | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """Record one correction (the writer the API uses) and commit it."""
    corr = record_correction(
        db,
        target_kind=target_kind,
        target_key=target_key,
        action=action,
        payload=payload,
        reason=reason,
        by="test-admin",
    )
    db.commit()
    return corr


def _projected_edges() -> list[tuple[str, str, str]]:
    """The projected ``company`` graph's edge triples (names + rel type)."""
    graph = project_mod.connect(get_settings())
    rows = graph.query(
        "MATCH (a:Entity)-[r]->(b:Entity) RETURN a.name, type(r), b.name"
    ).result_set
    return sorted((str(a), str(rel), str(b)) for a, rel, b in rows)


def _point_embeddings(db: Any) -> None:
    """Pin entity and chunk embeddings so retrieval is deterministic."""
    for (entity_id,) in db.execute("SELECT id FROM cmap.entity").fetchall():
        db.execute(
            "UPDATE cmap.entity SET embedding = %s::vector WHERE id = %s",
            (vector_literal(_direction(0.05)), entity_id),
        )
    for (chunk_id,) in db.execute("SELECT id FROM cmap.chunk").fetchall():
        db.execute(
            "UPDATE cmap.chunk SET embedding = %s::vector WHERE id = %s",
            (vector_literal(_direction(0.0)), chunk_id),
        )
    db.commit()


# --------------------------------------------------------- the named gate








# ------------------------------------------- the three points, beyond the gate




def test_never_merge_pair_keeps_names_apart_on_reruns(
    monkeypatch: pytest.MonkeyPatch, db: Any
) -> None:
    """Resolution point: a never-merge (reject) pair is respected on re-runs,
    so a name the human separated is never merged again after a rebuild."""
    monkeypatch.setenv("BRAIN_SCALEDOWN_ENABLED", "true")
    monkeypatch.setenv("SCALEDOWN_API_KEY", "test-scaledown-key")
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier-model")
    get_settings.cache_clear()
    fake_embeddings(monkeypatch)
    _fake(monkeypatch)
    source = _seed_text(db, "Jessica was mentioned.", "g1nevermerge")
    smith = _entity(db, "Person", "Jessica Smith", mentions=2, sources=1)
    db.execute(
        "UPDATE cmap.entity SET embedding = %s::vector WHERE id = %s",
        (vector_literal(_unit("jessica")), smith),
    )
    db.execute(
        "INSERT INTO cmap.entity_alias "
        "(entity_id, entity_type, normalized_name, lang, source) "
        "VALUES (%s, 'Person', 'jessica', 'en', 'resolve')",
        (smith,),
    )
    db.commit()

    # Control: without corrections the name joins Smith (alias and embedding
    # both match) — so the separation below is the correction's doing.
    control = _unresolved_mention(db, source, "Person", "Jessica", _unit("jessica"))
    run_resolve()
    assert (
        str(
            db.execute(
                "SELECT entity_id FROM cmap.mention WHERE id = %s", (control,)
            ).fetchone()[0]
        )
        == smith
    )
    db.execute("DELETE FROM cmap.mention WHERE id = %s", (control,))
    db.commit()

    _write(
        db,
        target_kind="entity",
        target_key=entity_key("Jessica Smith", "Person"),
        action="reject",
        payload={"pair": entity_key("Jessica", "Person")},
        reason="Two different people",
    )
    for rerun in ("first", "second"):
        mention_id = _unresolved_mention(
            db, source, "Person", "Jessica", _unit("jessica")
        )
        run_resolve()
        owner = str(
            db.execute(
                "SELECT entity_id FROM cmap.mention WHERE id = %s", (mention_id,)
            ).fetchone()[0]
        )
        assert owner != smith, f"never-merge ignored on the {rerun} run"
        # leave nothing behind, as a re-read would before resolution re-runs
        db.execute("DELETE FROM cmap.entity WHERE id = %s", (owner,))
        db.execute("DELETE FROM cmap.mention WHERE id = %s", (mention_id,))
        db.commit()


# ------------------------------------------------------ writer and migration


def test_resolve_writes_content_keyed_correction(
    client: Any, admin_headers: dict[str, str], db: Any
) -> None:
    """The review page's resolve write creates a correction keyed by content."""
    with db.cursor() as cur:
        cur.execute(
            "INSERT INTO cmap.entity (entity_type, canonical_name) "
            "VALUES ('Person', 'Jessica Vale'), ('Role', 'Licensing Manager') "
            "RETURNING id"
        )
        entity_id, other_id = (str(row[0]) for row in cur.fetchall())
    db.commit()
    relation_id = f"{entity_id}:{other_id}:PERFORMS"
    flag = client.post(
        "/flags",
        headers=admin_headers,
        json={"item_type": "relation", "item_id": relation_id, "note": "Made up"},
    ).json()["flag"]
    body = client.post(
        f"/flags/{flag['id']}/resolve",
        headers=admin_headers,
        json={"action": "reject"},
    )
    assert body.status_code == 200, body.text
    correction = body.json()["correction"]
    assert correction is not None
    assert correction["target_kind"] == "relation"
    assert correction["target_key"] == relation_key(
        "Jessica Vale", "Person", "PERFORMS", "Licensing Manager", "Role"
    )
    assert correction["action"] == "reject"
    assert correction["reason"] == "Made up"
    row = db.execute(
        "SELECT action, resolved_at IS NOT NULL FROM cmap.review_flag WHERE id = %s",
        (flag["id"],),
    ).fetchone()
    db.commit()
    assert row == ("reject", True)






# ------------------------------------------- #520 G4: feedback on an answer


@pytest.fixture()
def complain(db: Any, client: Any) -> Any:
    """Seed a historical answer and submit feedback through the retained endpoint."""
    from flow_seed import entity, mention, relation, source

    from brain import conversations
    from brain.api.deps import current_user

    src = source(db, "Approval guide")
    clerk = mention(db, src, entity(db, "Clerk", "Role"), "Clerk", "Role", "Clerk owns the log")
    log = mention(
        db, src, entity(db, "Approval log", "Document"), "Approval log", "Document",
        "Clerk owns the log",
    )
    relation(db, clerk, log, "OWNS")
    db.execute(
        "INSERT INTO cmap.entity_alias (entity_id, entity_type, normalized_name) "
        "SELECT entity_id, 'Role', 'clerk' FROM cmap.mention WHERE id = %s", (clerk,),
    )
    chunk = db.execute(
        "SELECT chunk_id::text FROM cmap.mention WHERE id = %s", (clerk,)
    ).fetchone()[0]
    db.commit()
    citations = [
        {"source_id": src, "chunk_id": chunk, "quote": quote}
        for quote in ("The Clerk  owns the log.", "The log is kept for a year")
    ]
    def _complain(
        headers: dict[str, str], kind: str = "wrong", note: str = "Ann does",
        citation: int | None = 1,
    ) -> Any:
        employee = current_user(headers["x-brain-token"], headers["x-user-id"])
        conversation = conversations.open_conversation(None, employee.employee_id)
        turn = conversations.record_turn(
            conversation, "Who owns the log?",
            {"answer_md": "The clerk [1].", "citations": citations, "answered": True},
        )["turn_id"]
        response = client.post(
            f"/answer/turns/{turn}/feedback", headers=headers,
            json={"kind": kind, "note": note, "citation": citation},
        )
        return turn, response

    _complain.chunk = chunk  # type: ignore[attr-defined]
    return _complain


def _disputes(db: Any, chunk: str) -> tuple[bool, list[str]]:
    from brain import gaps
    from brain.feedback import disputed_statements

    db.rollback()
    gaps.refresh_gaps()
    found = [g["question"] for g in gaps.load_gaps(db) if g["kind"] == "contradiction"]
    return disputed_statements(db, [chunk]) == {chunk: ["Clerk owns the log"]}, found


def test_feedback_creates_review_item(
    db: Any, client: Any, complain: Any, user_headers: dict[str, str],
    admin_headers: dict[str, str],
) -> None:
    turn, response = complain(user_headers, "out_of_date", "It moved to Ann in May.")
    assert response.status_code == 200
    (note,) = client.get("/corrections/notes", headers=admin_headers).json()["notes"]
    assert note["id"] == response.json()["note_id"]
    assert note["what_is_wrong"] == (
        "This is out of date: the answer to “Who owns the log?” (about: Clerk owns Approval log)"
    )
    assert note["correction_text"] == "It moved to Ann in May."
    kinds = [r[0] for r in db.execute("SELECT kind FROM cmap.job").fetchall()]
    assert "triage_correction_note" in kinds
    # Said again: replaced, not doubled. Somebody else's answer: refused.
    url = f"/answer/turns/{turn}/feedback"
    again = client.post(url, json={"kind": "wrong", "note": "Bob"}, headers=user_headers)
    assert again.status_code == 200
    notes = client.get("/corrections/notes", headers=admin_headers).json()["notes"]
    assert [n["correction_text"] for n in notes] == ["Bob"]
    assert client.post(
        url, json={"kind": "wrong", "note": "x"}, headers=admin_headers
    ).status_code == 404
    assert client.post(
        url, json={"kind": "wrong", "note": " "}, headers=user_headers
    ).status_code == 400
    # One report from somebody whose work it is not disputes nothing yet.
    assert _disputes(db, complain.chunk) == (False, [])


def test_owner_feedback_creates_contradiction(
    db: Any, client: Any, complain: Any, user_headers: dict[str, str],
    admin_headers: dict[str, str],
) -> None:
    from brain import disagreement_read as contradictions
    from brain.answer import answer as answer_mod
    from brain.api import mcp_capabilities

    # The directory knows the job title; the employee's own role field is blank.
    db.execute(
        "INSERT INTO cmap.employee_flags (employee_id, job_title) "
        "SELECT id, 'Clerk' FROM public.employees WHERE name = 'Test Employee' "
        "ON CONFLICT (employee_id) DO UPDATE SET job_title = 'Clerk'"
    )
    db.commit()
    said = "Employees say this is no longer right: Clerk owns Approval log"
    try:
        # Pointing at nothing, or at another statement, discredits nothing.
        for citation in (None, 2, 3):
            complain(user_headers, citation=citation)
        assert _disputes(db, complain.chunk) == (False, [])
        _, response = complain(user_headers)
        assert _disputes(db, complain.chunk) == (True, [f"Which is right today? {said}"])
        page = client.get("/contradictions", headers=user_headers).json()["contradictions"]
        assert [(c["status"], c["summary"]) for c in page] == [("open", said)]
        assert contradictions.disagreement_lines(db) == [f"{said} (Approval guide)"]
        listed = mcp_capabilities.list_open_contradictions({})["contradictions"]
        assert [len(c["provenance"]) for c in listed] == [1]
        passage = {"id": complain.chunk, "text": "Clerk owns the log. It is kept for a year."}
        quotes = [
            {"chunk_id": complain.chunk, "quote": quote}
            for quote in ("Clerk owns the log", "It is kept for a year")
        ]
        answer_mod._mark_disputed([passage], quotes)
        assert "right; say so when you use it: “Clerk owns the log”]" in (
            answer_mod._passage_text(passage)
        )
        assert ["note" in quote for quote in quotes] == [True, False]
        # Reviewed: the dispute is over by itself.
        note = response.json()["note_id"]
        client.post(f"/corrections/notes/{note}/dismiss", headers=admin_headers)
        assert _disputes(db, complain.chunk) == (False, [])
        page = client.get("/contradictions", headers=user_headers).json()["contradictions"]
        assert [c["status"] for c in page] == ["resolved"]
    finally:
        db.rollback()
        db.execute("DELETE FROM cmap.employee_flags WHERE job_title = 'Clerk'")
        db.commit()


def test_feedback_needs_three_independent_or_owner(
    db: Any, complain: Any, user_headers: dict[str, str]
) -> None:
    from brain.feedback import sync_disputes

    for _ in range(3):
        complain(user_headers)
    assert _disputes(db, complain.chunk) == (False, [])  # one person, three times
    for n in range(2):
        db.execute(
            "INSERT INTO cmap.answer_feedback (turn_id, employee_id, kind, question, note_id, "
            "relation_ids) SELECT gen_random_uuid(), gen_random_uuid(), 'wrong', question, "
            "note_id, relation_ids FROM cmap.answer_feedback ORDER BY created_at LIMIT 1"
        )
        sync_disputes(db)
        db.commit()
        assert _disputes(db, complain.chunk)[0] is (n == 1)


def test_edits_never_run_beside_a_name_runs_write(
    db: Any,
    client: Any,
    admin_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An entry edit waits a few seconds for a name run's write, then says so."""
    source = _seed_text(db, "Variety Stores sent the order.", "edit-lock")
    old = _entity(db, "Customer", "Variety Stores")
    new = _entity(db, "Customer", "Variety Wholesalers")
    mention = _mention(db, source, "Customer", "Variety Stores", old)
    edits = [
        ("merge", {"into": new}),
        ("split", {"mention_ids": [mention], "into": {"entity_id": new}}),
        ("alias", {"alias": "Variety", "mode": "remove"}),
        ("rename", {"name": "Variety"}),
        ("type", {"entity_type": "Vendor"}),
    ]
    before = db.execute("SELECT count(*) FROM cmap.correction").fetchone()
    db.commit()
    with get_pool().connection() as name_run:
        assert try_entity_write_lock(name_run, wait_seconds=0)
        try:
            start = time.monotonic()
            answer = client.post(
                f"/entities/{old}/merge", headers=admin_headers, json={"into": new}
            )
            assert answer.status_code == 409
            assert 4.5 < time.monotonic() - start < 8
            monkeypatch.setattr(entities, "LOCK_WAIT_SECONDS", 0)
            for action, body in edits:
                answer = client.post(
                    f"/entities/{old}/{action}", headers=admin_headers, json=body
                )
                assert answer.status_code == 409, action
                assert "try again in a few minutes" in answer.json()["detail"]
        finally:
            release_entity_write_lock(name_run)
    assert db.execute("SELECT count(*) FROM cmap.correction").fetchone() == before
    db.commit()

    # A batch that ends within the wait does not refuse the person.
    monkeypatch.setattr(entities, "LOCK_WAIT_SECONDS", 5.0)
    with get_pool().connection() as name_run:
        assert try_entity_write_lock(name_run, wait_seconds=0)
        batch = threading.Timer(1, release_entity_write_lock, (name_run,))
        batch.start()
        answer = client.post(
            f"/entities/{old}/merge", headers=admin_headers, json={"into": new}
        )
        batch.join()
    assert answer.status_code == 200
    assert db.execute(
        "SELECT entity_id::text FROM cmap.mention WHERE id = %s", (mention,)
    ).fetchone() == (new,)
    db.commit()
    # The lock ends with the request.
    with get_pool().connection() as conn:
        assert try_entity_write_lock(conn, wait_seconds=0)
        release_entity_write_lock(conn)
