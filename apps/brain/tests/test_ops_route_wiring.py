"""Exercise the shared operational API, pool and public MCP privacy boundary."""

from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.responses import Response, StreamingResponse
from test_ops_isolation import ops_dsn as ops_dsn

from brain import db as brain_db
from brain.api import deps, mcp
from brain.intake import mail_copies
from brain.mail_privacy import MailPrivacyMiddleware
from ops.api.routes import router
from ops.beliefs import SupportSet, record_claim_version
from ops.db import close_pools, connect, pooled
from ops.graph_store import Citation, SupportRef
from ops.intake_adapter import Message, ingest_message

EMPLOYEE = uuid4()
OTHER = uuid4()
EMPLOYEE_HEADERS = {"x-brain-token": "fixture-brain", "x-user-id": str(EMPLOYEE)}
OTHER_HEADERS = {"x-brain-token": "fixture-brain", "x-user-id": str(OTHER)}
SERVICE_HEADERS = {"Authorization": "Bearer fixture-mcp"}


@pytest.fixture
def service(ops_dsn: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("DATABASE_URL", ops_dsn)
    monkeypatch.setattr(brain_db, "get_pool", lambda: SimpleNamespace(connection=lambda: connect(ops_dsn)))
    monkeypatch.setattr(deps, "get_pool", brain_db.get_pool)
    monkeypatch.setattr(deps, "EMPLOYEE_LOOKUP_SQL", "SELECT %s::text, false")
    config = SimpleNamespace(brain_shared_token="fixture-brain", oracle_mcp_token="fixture-mcp")
    monkeypatch.setattr(deps, "get_settings", lambda: config)
    monkeypatch.setattr(mcp, "get_settings", lambda: config)
    monkeypatch.setattr(mail_copies, "current_rights_version", lambda _: 0)
    usage = 0

    def count(_day: object, calls: int, _usd: float, *, check_ceiling: bool = False) -> None:
        nonlocal usage
        if check_ceiling and usage + calls > 3:
            raise mcp.RpcError(mcp.CEILING_HIT, "Daily MCP call ceiling reached.")
        usage += calls

    monkeypatch.setattr(mcp, "_record_usage", count)
    app = FastAPI()
    app.add_middleware(MailPrivacyMiddleware)
    app.include_router(router)
    app.include_router(mcp.router)

    @app.get("/export")
    def export() -> Response:
        return StreamingResponse(iter([b"private content"]), media_type="text/csv")

    @app.get("/invalid-json")
    def invalid_json() -> Response:
        return Response("private content", media_type="application/json")

    with TestClient(app) as client:
        yield client
    close_pools()


def invoke(client: TestClient, headers: dict[str, str], **arguments: str) -> dict:
    response = client.post("/mcp", headers=headers, json={
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "invoke_tool", "arguments": {
            "name": "search_business_knowledge", "arguments": arguments,
        }},
    })
    assert response.status_code == 200, response.text
    return response.json()


def test_pool_scope_is_transaction_local(service: TestClient) -> None:
    with pooled(employee_id=EMPLOYEE) as conn:
        assert conn.execute("SELECT current_user, current_setting('ops.employee_id')").fetchone() == (
            "oracle_ops", str(EMPLOYEE),
        )
        first_pid = conn.info.backend_pid
    with pooled(employee_id=OTHER) as conn:
        assert conn.info.backend_pid == first_pid
        assert conn.execute("SELECT current_setting('ops.employee_id')").fetchone() == (str(OTHER),)
    with pooled() as conn:
        assert conn.execute("SELECT current_setting('ops.employee_id')").fetchone() == ("",)
    with pooled(lane="worker", employee_id=EMPLOYEE) as conn:
        assert conn.info.backend_pid != first_pid


def test_mcp_and_http_share_file_access_and_budgets(service: TestClient, ops_dsn: str) -> None:
    title = f"Sample specification {uuid4().hex}.pdf"
    with connect(ops_dsn) as conn:
        file_id = ingest_message(conn, Message(
            "uploaded_file_restricted", uuid4().hex, "First authorized file passage.", "test", "copy",
            author="Original speaker", raw_meta={"title": title}, allowed_employee_ids=(EMPLOYEE,),
        ))
        conn.execute(
            """INSERT INTO ops.evidence_span
               (evidence_id, revision_id, span_index, byte_start, byte_end, span_text)
               SELECT evidence_id, id, n, n, n + 1, 'Authorized continuation ' || n
               FROM ops.evidence_revision CROSS JOIN generate_series(1, 13) n WHERE evidence_id = %s""",
            (file_id,),
        )
    try:
        assert service.post("/mcp", headers={"Authorization": "Bearer fixture-brain"}).status_code == 401
        assert service.post("/missing-mcp").status_code == 404
        too_long = invoke(service, SERVICE_HEADERS, question="x" * 2000 + "tail")
        assert too_long["error"]["code"] == mcp.QUESTION_TOO_LONG

        question = f'Read "{title}"'
        expected = service.post("/ops/answer", headers=EMPLOYEE_HEADERS, json={"question": question})
        assert expected.status_code == 200, expected.text
        page = expected.json()
        assert len(page["sentences"]) == 12
        assert page["sentences"][0]["citations"][0]["said_by"] == "Original speaker"
        mcp_page = invoke(service, EMPLOYEE_HEADERS, question=question)["result"]["structuredContent"]
        assert {key: mcp_page[key] for key in page} == mcp._wrap_untrusted_quotes(page)
        after = service.post("/ops/answer", headers=EMPLOYEE_HEADERS, json={
            "question": question, **page["continuation"],
        }).json()
        assert len(after["sentences"]) == 2 and after["continuation"] is None

        hidden = invoke(service, SERVICE_HEADERS, question=question, file_id=str(file_id))
        assert hidden["result"]["structuredContent"]["sentences"] == []
        other = invoke(service, OTHER_HEADERS, question=question, file_id=str(file_id))
        assert other["result"]["structuredContent"]["sentences"] == []
        assert invoke(service, EMPLOYEE_HEADERS, question=question)["error"]["code"] == mcp.CEILING_HIT
        assert service.get("/export").status_code == 503
        assert service.get("/invalid-json").status_code == 503
    finally:
        with connect(ops_dsn) as conn:
            conn.execute("DELETE FROM ops.query_trace WHERE employee_id = ANY(%s)", ([EMPLOYEE, OTHER],))
            conn.execute("DELETE FROM ops.evidence_item WHERE id = %s", (file_id,))


def test_bitemporal_correction_scope_is_visible_in_related_answers(service: TestClient, ops_dsn: str) -> None:
    key, unrelated = uuid4().hex, uuid4().hex
    start = datetime(2026, 12, 10, tzinfo=UTC)
    known = datetime(2026, 12, 20, tzinfo=UTC).isoformat()
    with connect(ops_dsn) as conn:
        source = ingest_message(conn, Message(
            "workspace_doc", key, "Authorized fixture evidence.", "test", "copy",
        ))
        span = conn.execute("SELECT id FROM ops.evidence_span WHERE evidence_id = %s", (source,)).fetchone()
        witness = conn.execute("SELECT independence_key FROM ops.evidence_occurrence WHERE evidence_id = %s",
                               (source,)).fetchone()
        assert span and witness
        supports = [SupportSet("fixture", (SupportRef(witness[0], Citation(evidence_span_id=span[0])),))]
        claim = record_claim_version(
            conn, key, claim_kind="practice", statement="Synthetic packaging cadence is weekly.",
            valid_from=start, known_from=start, support_sets=supports,
        )
        record_claim_version(conn, unrelated, claim_kind="practice", statement="Synthetic fabric takes three days.",
                             valid_from=start, known_from=start, support_sets=supports)
    try:
        corrected = service.post(f"/ops/beliefs/{claim}/correct", headers=EMPLOYEE_HEADERS, json={
            "statement": "Synthetic packaging cadence is daily.", "reason": "Approved packaging schedule.",
        })
        assert corrected.status_code == 200, corrected.text

        def ask(question: str, **cutoffs: str) -> list[dict]:
            response = service.post("/ops/answer", headers=EMPLOYEE_HEADERS, json={"question": question, **cutoffs})
            assert response.status_code == 200, response.text
            return response.json()["sentences"]

        assert "daily." in ask("packaging cadence")[0]["finding"]
        assert "Approved packaging schedule." in ask(key)[0]["finding"]
        assert "weekly." in ask(key, valid_as_of=known, known_as_of=known)[0]["finding"]
        assert not ask(key, valid_as_of="2026-12-01T00:00:00Z", known_as_of=known)
        assert "three days." in ask(unrelated)[0]["finding"]
        assert "Approved packaging schedule" not in str(ask(unrelated))
    finally:
        with connect(ops_dsn) as conn:
            conn.execute("DELETE FROM ops.query_trace WHERE employee_id = %s", (EMPLOYEE,))
            conn.execute("DELETE FROM ops.claim WHERE claim_key = ANY(%s)", ([key, unrelated],))
            conn.execute("DELETE FROM ops.evidence_item WHERE id = %s", (source,))



def test_lifespan_wires_pop_admin_model_assignments(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain import main
    from brain.config import Settings
    from ops.answer.rerank import Purpose
    from ops.answer.retrieve import Sentence
    from ops.answer.verify import Verified

    settings = Settings(shared_ai_database_url="postgresql://fixture.invalid/fixture")
    seen: list[str] = []
    monkeypatch.setattr(main, "get_settings", lambda: settings)
    monkeypatch.setattr(main, "flush_runtime_observations", lambda: None)
    monkeypatch.setattr(main, "read_runtime_config", lambda _: {
        "assignments": [
            {"feature_key": stage, "primary_model": model}
            for stage, model in [
                ("ops_answer", "fixture-answer-model"),
                ("ops_rerank", "fixture-rerank-model"),
                ("ops_embed", "fixture-embed-model"),
            ]
        ],
    })
    monkeypatch.setattr(main.embed, "openrouter_api_key", lambda _: "fixture-provider-key")
    seen_input_types: list[str] = []
    monkeypatch.setattr(
        main.embed,
        "_embeddings_payload",
        lambda texts, _, model, input_type="document": (
            seen_input_types.append(input_type) or {"model": model, "input": texts}
        ),
    )

    def embed_response(_url: str, *, json: dict, **_options: object):
        seen.append(json["model"])
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: {
            "data": [{"index": 0, "embedding": [1.0] * 1024}],
        })

    def select_response(payload: dict, **_options: object) -> dict:
        seen.append(payload["model"])
        return {"choices": [{"message": {"content": "[0]"}}], "usage": {"cost": 0.01}}

    monkeypatch.setattr(main.httpx, "post", embed_response)
    monkeypatch.setattr(main.stage_chat.llm, "post_chat_with_rescue", select_response)
    app = FastAPI(lifespan=main._lifespan)
    with TestClient(app):
        seat = app.state.ops_answer_seat
        assert seat.name == "ops_answer"
        assert len(seat.embed("Fixture question")) == 1024
        purpose = Purpose("trace_work", (), ())
        row = Verified(Sentence.model_validate({
            "finding": "Fixture finding", "badge": "Observed Practice", "citations": [{
                "kind": "said", "origin": "workspace_doc", "evidence_span_id": "1",
                "said_at": "2026-12-20T12:00:00Z", "quote": "Fixture quote",
            }],
        }), (1,))
        assert seat.rerank("Fixture", purpose, [row]).indices == [0]
        assert seat.synthesize("Fixture", purpose, [row]).indices == [0]
    assert seen == ["fixture-embed-model", "fixture-rerank-model", "fixture-answer-model"]
    assert seen_input_types == ["query"]
