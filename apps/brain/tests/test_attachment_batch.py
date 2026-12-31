"""Attachment vision uses synchronous Luna and can drain legacy batches."""
import json
from datetime import UTC, datetime
from unittest.mock import MagicMock

import httpx
import pytest
from PIL import Image

from brain import llm
from brain.config import Settings
from brain.read import attachment_batch, vision


def _image(tmp_path):
    png = tmp_path / "synthetic.png"
    Image.new("RGB", (2, 2), (255, 0, 0)).save(png)
    return png.read_bytes()


def _saved_state(monkeypatch):
    def save(self, state):
        self.job["payload"][attachment_batch.CHECKPOINT] = state
        return True

    monkeypatch.setattr(attachment_batch.AttachmentBatch, "_save", save)


def test_retracted_attachment_without_checkpoint_stops_before_read(monkeypatch):
    from brain.read import pipeline

    now = datetime.now(UTC)
    pool = MagicMock()
    conn = pool.connection.return_value.__enter__.return_value
    conn.execute.return_value.fetchone.return_value = (
        "source", "image", "scan.png", "scan.png", None, None, now,
        "clickup", "full", "attachment", now,
    )
    monkeypatch.setattr(pipeline, "get_pool", lambda: pool)
    storage = MagicMock()
    monkeypatch.setattr(pipeline.storage_mod, "get_storage", storage)
    set_read_state = MagicMock()
    monkeypatch.setattr(pipeline, "set_read_state", set_read_state)
    assert pipeline.handle_read_source({"payload": {"source_id": "source"}}) is None
    storage.assert_not_called()
    set_read_state.assert_not_called()


@pytest.mark.parametrize("checkpointed", [False, True], ids=["fresh", "checkpointed-flowchart"])
def test_attachment_uses_configured_models_for_uncached_passes(monkeypatch, tmp_path, checkpointed):
    from brain.read import pipeline

    cfg = Settings(
        brain_straitly_api_key="straitly-test",
        brain_openai_api_key="openai-test",
        brain_vision_model="openai-direct/gpt-6-vision",
        brain_workflow_vision_model="openai/gpt-5.2",
    )
    data = _image(tmp_path)
    job = {"payload": {"source_id": "source"}}
    if checkpointed:
        legacy = attachment_batch.AttachmentBatch(job, cfg)
        with attachment_batch.use_batch(legacy):
            assert vision.visual_read(data, "image/png", settings=cfg) == {}
        job["payload"][attachment_batch.CHECKPOINT] = {"results": {
            next(iter(legacy.requests)): {
                "payload": {"page_text": "cached", "diagram": {"kind": "flowchart"}},
                "usage": {},
            },
        }}
    calls = []

    def post(url, **kwargs):
        calls.append((url, kwargs["json"]["model"]))
        response = {"page_text": "synchronous"}
        if checkpointed:
            response["diagram"] = {"kind": "flowchart", "edges": [{"from": "A", "to": "B"}]}
        return httpx.Response(
            200, json={"choices": [{"message": {"content": json.dumps(response)}}]}
        )

    monkeypatch.setattr(llm.httpx, "post", post)
    pool = MagicMock()
    conn = pool.connection.return_value.__enter__.return_value
    conn.execute.return_value.fetchone.return_value = (
        "source", "image", "scan.png", "scan.png", None, None, datetime.now(UTC),
        None, "full", "attachment", None,
    )
    monkeypatch.setattr(pipeline, "get_pool", lambda: pool)
    monkeypatch.setattr(pipeline.email_files, "may_read", lambda source_id: True)
    monkeypatch.setattr(pipeline, "get_settings", lambda: cfg)
    monkeypatch.setattr(pipeline.storage_mod, "get_storage", lambda: MagicMock(download=lambda _: data))
    monkeypatch.setattr(pipeline, "set_read_state", MagicMock())
    monkeypatch.setattr(pipeline, "_record_read_notes", MagicMock())
    store = MagicMock(return_value=[])
    monkeypatch.setattr(pipeline, "_store_chunks", store)
    monkeypatch.setattr(pipeline, "resolve_and_store", MagicMock())
    monkeypatch.setattr(pipeline, "source_chain_ended", MagicMock())
    monkeypatch.setattr(pipeline, "read_chunks", lambda _, raw, usage, **_kw: [
        vision.visual_read(raw, settings=cfg, usage=usage)
    ])
    submit = MagicMock(side_effect=AssertionError("must not submit a new batch"))
    monkeypatch.setattr(attachment_batch.AttachmentBatch, "submit", submit)

    assert pipeline.handle_read_source(job) is None
    visual, = store.call_args.args[1]
    assert visual["page_text"] == ("cached" if checkpointed else "synchronous")
    if checkpointed:
        assert visual["diagram"]["edges"] == [{"from": "A", "to": "B"}]
    expected_model = "gpt-5.2" if checkpointed else "gpt-6-vision"
    assert calls == [(f"{llm.OPENAI_BASE_URL}/chat/completions", expected_model)]
    submit.assert_not_called()


def test_reads_luna_batch_after_reclaim_and_never_calls_live_vision(monkeypatch, tmp_path):
    calls = []
    provider_state = "in_progress"
    request_id = None
    expected = {"page_text": "ORDER 4317", "diagram": None, "unreadable_regions": []}

    def provider(request):
        nonlocal request_id
        calls.append((request.method, request.url.path))
        if request.method == "POST" and request.url.path.endswith("/files"):
            assert b"data:image/png;base64," in request.content
            assert b'"model": "gpt-6-luna"' in request.content
            for line in request.content.splitlines():
                if line.startswith(b'{"custom_id"'):
                    request_id = json.loads(line)["custom_id"]
            return httpx.Response(200, json={"id": "file_input", "created_at": 100})
        if request.method == "POST" and request.url.path.endswith("/batches"):
            return httpx.Response(200, json={"id": "batch_id"})
        if request.method == "GET" and request.url.path.endswith("/batch_id"):
            return httpx.Response(200, json={
                "status": provider_state,
                "output_file_id": "file_output" if provider_state == "completed" else None,
            })
        if request.method == "GET" and request.url.path.endswith("/content"):
            return httpx.Response(200, text=json.dumps({
                "custom_id": request_id,
                "response": {"status_code": 200, "body": {
                    "usage": {"total_tokens": 17},
                    "output": [{"type": "message", "content": [
                        {"type": "output_text", "text": json.dumps(expected)}
                    ]}],
                }},
            }))
        if request.method == "DELETE":
            return httpx.Response(200)
        raise AssertionError(request.url.path)

    _saved_state(monkeypatch)
    monkeypatch.setattr(
        attachment_batch.AttachmentBatch, "_client",
        lambda _: httpx.Client(base_url="https://example.test/v1", transport=httpx.MockTransport(provider)),
    )

    def unexpected(*args, **kwargs):
        raise AssertionError("Synchronous vision must not be used for an attachment")

    monkeypatch.setattr(vision, "_post_chat", unexpected)
    img = _image(tmp_path)
    job = {"payload": {}}
    settings = Settings()
    first = attachment_batch.AttachmentBatch(job, settings)
    with attachment_batch.use_batch(first):
        assert vision.visual_read(img, settings=settings) == {}
        assert vision.visual_read(img, settings=settings) == {}
    assert first.incomplete
    assert len(first.requests) == 1
    first.submit()

    resumed = attachment_batch.AttachmentBatch(job, settings)
    assert not resumed.collect(vision.parse_visual_json)
    provider_state = "completed"
    assert resumed.collect(vision.parse_visual_json)
    usage = {}
    with attachment_batch.use_batch(resumed):
        assert vision.visual_read(img, settings=settings, usage=usage) == expected
    assert usage == {"vision_calls": 1, "vision_tokens": 17}
    assert not resumed.incomplete
    assert calls.count(("POST", "/v1/files")) == 1
    assert calls.count(("POST", "/v1/batches")) == 1
    assert calls[-2:] == [("DELETE", "/v1/files/file_input"), ("DELETE", "/v1/files/file_output")]


def test_existing_remote_batch_is_recovered_before_creating_again(monkeypatch):
    _saved_state(monkeypatch)
    def provider(request):
        assert request.method == "GET"
        return httpx.Response(200, json={"data": [
            {"id": "batch_existing", "input_file_id": "file_input", "created_at": 101}
        ]})

    job = {"payload": {attachment_batch.CHECKPOINT: {"pending": {
        "file": "file_input", "uploaded_at": 100, "creating": True, "requests": ["one"],
    }}}}
    batch = attachment_batch.AttachmentBatch(job, Settings())
    monkeypatch.setattr(
        batch, "_client",
        lambda: httpx.Client(base_url="https://example.test/v1", transport=httpx.MockTransport(provider)),
    )
    assert not batch.collect(vision.parse_visual_json)
    assert batch.checkpoint["pending"]["id"] == "batch_existing"


def test_collect_only_discards_uploaded_file_without_creating_batch(monkeypatch):
    _saved_state(monkeypatch)
    job = {"payload": {attachment_batch.CHECKPOINT: {
        "pending": {"file": "file_input", "creating": True, "uploaded_at": 100},
        "results": {"cached": {"payload": {"page_text": "saved"}, "usage": {}}},
    }}}
    calls = []

    def provider(request):
        calls.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json={"data": [], "has_more": False})
        assert request.method == "DELETE"
        return httpx.Response(200)

    batch = attachment_batch.AttachmentBatch(job, Settings(), collect_only=True)
    monkeypatch.setattr(
        batch, "_client",
        lambda: httpx.Client(base_url="https://example.test/v1", transport=httpx.MockTransport(provider)),
    )
    assert batch.collect(vision.parse_visual_json)
    assert "pending" not in batch.checkpoint
    assert batch.checkpoint["results"]["cached"]["payload"] == {"page_text": "saved"}
    assert calls == [("GET", "/v1/batches"), ("DELETE", "/v1/files/file_input")]


def test_pending_provider_batch_releases_claim_without_using_an_attempt(db):
    from brain import worker

    job_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, state, attempts, started_at) "
        "VALUES ('read_source', '{\"attachment_vision_batch\": {\"pending\": {\"id\": \"batch_1\"}}}', "
        "'running', 1, now()) RETURNING id"
    ).fetchone()[0]
    db.commit()
    assert worker.record_result(job_id, None, attachment_batch.AttachmentReadDeferred()) == "queued"
    result = db.execute(
        "SELECT state, attempts, started_at, payload->'attachment_vision_batch' "
        "->'pending'->>'id', run_after > now() FROM cmap.job WHERE id=%s",
        (job_id,),
    ).fetchone()
    assert result == ("queued", 0, None, "batch_1", True)
    db.commit()
    assert worker.finish_job(job_id, None) == "done"
    assert db.execute("SELECT payload FROM cmap.job WHERE id=%s", (job_id,)).fetchone() == ({},)


def test_checkpoint_writes_jsonb_and_deleted_source_cleans_remote_file(db, monkeypatch):
    from brain.intake.retract import retract_or_delete_source_data
    from brain.read.pipeline import handle_read_source

    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, original_filename, storage_path, sha256, bytes, "
        "origin, provider_item_type) VALUES ('image', 'test', 'scan.png', 'test/scan.png', "
        "'batch-test-sha', 10, 'clickup', 'attachment') RETURNING id"
    ).fetchone()[0]
    payload = {"source_id": str(source_id)}
    job_id, started_at = db.execute(
        "INSERT INTO cmap.job (kind, payload, state, started_at) "
        "VALUES ('read_source', jsonb_build_object('source_id', %s::text), 'running', now()) "
        "RETURNING id, started_at", (str(source_id),),
    ).fetchone()
    db.commit()
    job = {"id": job_id, "started_at": started_at, "payload": payload}
    batch = attachment_batch.AttachmentBatch(job, Settings())
    assert batch._save({"pending": {"file": "file_input"}, "results": {"page": {"payload": "text"}}})
    assert db.execute(
        "SELECT payload->'attachment_vision_batch'->'results' FROM cmap.job WHERE id=%s",
        (job_id,),
    ).fetchone() == ({"page": {"payload": "text"}},)
    db.commit()
    retract_or_delete_source_data(db, [str(source_id)], hard_delete=True)
    db.commit()
    job["payload"] = db.execute("SELECT payload FROM cmap.job WHERE id=%s", (job_id,)).fetchone()[0]
    db.commit()
    assert job["payload"][attachment_batch.CHECKPOINT] == {"pending": {"file": "file_input"}}
    calls = []

    def provider(request):
        calls.append((request.method, request.url.path))
        return httpx.Response(200)

    monkeypatch.setattr(
        attachment_batch.AttachmentBatch, "_client",
        lambda _: httpx.Client(base_url="https://example.test/v1", transport=httpx.MockTransport(provider)),
    )
    assert handle_read_source(job) is None
    assert calls == [("DELETE", "/v1/files/file_input")]


@pytest.mark.parametrize("status", ["completed", "expired"])
@pytest.mark.parametrize("collect_only", [False, True])
def test_partial_results_reuse_completed_pages(monkeypatch, status, collect_only):
    job = {"payload": {}}
    batch = attachment_batch.AttachmentBatch(job, Settings())
    _saved_state(monkeypatch)
    batch.request("Return JSON", "data:image/png;base64,first")
    batch.request("Return JSON", "data:image/png;base64,second")
    first, second = list(batch.requests)
    batch._save({"pending": {"file": "file_input", "id": "batch_initial", "requests": [first, second]}})

    def provider(request):
        if request.method == "DELETE":
            return httpx.Response(200)
        if request.url.path.endswith("/batch_initial"):
            return httpx.Response(200, json={"status": status, "output_file_id": "file_output"})
        return httpx.Response(200, text=json.dumps({
            "custom_id": first,
            "response": {"status_code": 200, "body": {
                "output": [{"type": "message", "content": [
                    {"type": "output_text", "text": '{"page_text":"saved"}'}
                ]}],
            }},
        }))

    monkeypatch.setattr(
        attachment_batch.AttachmentBatch, "_client",
        lambda _: httpx.Client(base_url="https://example.test/v1", transport=httpx.MockTransport(provider)),
    )
    batch.collect_only = collect_only
    if collect_only:
        assert batch.collect(vision.parse_visual_json)
    else:
        with pytest.raises(attachment_batch.AttachmentBatchError, match="did not complete"):
            batch.collect(vision.parse_visual_json)
    resumed = attachment_batch.AttachmentBatch(job, Settings(), collect_only=collect_only)
    assert resumed.request("Return JSON", "data:image/png;base64,first")["payload"] == {"page_text": "saved"}
    assert resumed.request("Return JSON", "data:image/png;base64,second") is None
    assert list(resumed.requests) == ([] if collect_only else [second])


def test_retracted_during_collect_stops_before_rereading_or_uploading(monkeypatch):
    from brain.read import pipeline

    now = datetime.now(UTC)
    job = {
        "id": 1,
        "started_at": now,
        "payload": {
            "source_id": "test-source",
            attachment_batch.CHECKPOINT: {"pending": {
                "file": "file_input", "id": "batch_id", "requests": ["page"],
            }},
        },
    }
    pool = MagicMock()
    conn = pool.connection.return_value.__enter__.return_value
    retracted = False

    def execute(sql, params):
        result = MagicMock(rowcount=1)
        if sql.startswith("SELECT id, kind"):
            result.fetchone.return_value = (
                "test-source", "image", "scan.png", "scan.png", None, None, now,
                "clickup", "full", "attachment", None,
            )
        elif sql.startswith("SELECT 1"):
            result.fetchone.return_value = None if retracted else (1,)
        return result

    def provider(request):
        nonlocal retracted
        assert request.method != "POST", "A retracted attachment must never be uploaded again"
        if request.method == "DELETE":
            return httpx.Response(200)
        if request.url.path.endswith("/batch_id"):
            return httpx.Response(200, json={"status": "completed", "output_file_id": "file_output"})
        assert request.url.path.endswith("/content")
        retracted = True
        return httpx.Response(200, text=json.dumps({
            "custom_id": "page",
            "response": {"status_code": 200, "body": {"output": [{
                "type": "message", "content": [{"type": "output_text", "text": "{}"}],
            }]}},
        }))

    conn.execute.side_effect = execute
    monkeypatch.setattr(pipeline, "get_pool", lambda: pool)
    monkeypatch.setattr(attachment_batch, "get_pool", lambda: pool)
    storage = MagicMock()
    monkeypatch.setattr(pipeline.storage_mod, "get_storage", lambda: storage)
    monkeypatch.setattr(
        attachment_batch.AttachmentBatch, "_client",
        lambda _: httpx.Client(base_url="https://example.test/v1", transport=httpx.MockTransport(provider)),
    )
    assert pipeline.handle_read_source(job) is None
    assert retracted
    assert job["payload"][attachment_batch.CHECKPOINT] == {}
    storage.download.assert_not_called()


@pytest.mark.parametrize("workflow", [False, True], ids=["mixed-page", "workflow-pass"])
def test_optional_batch_errors_reach_reader_fallback(monkeypatch, tmp_path, workflow):
    from brain.read import pdf

    _saved_state(monkeypatch)
    img = _image(tmp_path)
    settings = Settings(brain_workflow_vision_model="workflow-model")
    monkeypatch.setattr(vision, "get_settings", lambda: settings)
    job = {"payload": {}}
    batch = attachment_batch.AttachmentBatch(job, settings)
    expected = {"page_text": "Native text", "diagram": {
        "kind": "flowchart", "edges": [{"from": "A", "to": "B"}],
    }}
    if workflow:
        with attachment_batch.use_batch(batch):
            vision.visual_read(img)
        first_pass = next(iter(batch.requests))
        batch._save({"results": {first_pass: {"payload": expected, "usage": {}}}})
        batch = attachment_batch.AttachmentBatch(job, settings)

    def read():
        if workflow:
            return vision.visual_read(img)
        (chunk,) = pdf._read_pages([pdf._Page(1, "Native text", img, False)], None)
        return chunk.text

    with attachment_batch.use_batch(batch):
        read()
    request_id, = batch.requests
    calls = []

    def provider(request):
        calls.append(request.method)
        if request.method == "POST":
            if request.url.path.endswith("/files"):
                return httpx.Response(200, json={"id": "file_input", "created_at": 100})
            return httpx.Response(200, json={"id": "batch_id"})
        if request.method == "DELETE":
            return httpx.Response(200)
        if request.url.path.endswith("/batch_id"):
            return httpx.Response(200, json={"status": "completed", "error_file_id": "file_error"})
        return httpx.Response(200, text=json.dumps({
            "custom_id": request_id, "error": {"message": "Vision request failed"},
        }))

    monkeypatch.setattr(
        attachment_batch.AttachmentBatch, "_client",
        lambda _: httpx.Client(base_url="https://example.test/v1", transport=httpx.MockTransport(provider)),
    )
    batch.submit()
    resumed = attachment_batch.AttachmentBatch(job, settings)
    assert resumed.collect(vision.parse_visual_json)
    notes = vision.start_read_notes()
    with attachment_batch.use_batch(resumed):
        assert read() == (expected if workflow else "Native text")
    assert notes
    assert not resumed.incomplete
    assert calls.count("POST") == 2


@pytest.mark.parametrize("hard_delete", [False, True])
def test_slow_orphan_cleanup_aborts_withdrawal(db, monkeypatch, hard_delete):
    """#768 B1: a timed-out cleanup must leave the source available for retry."""
    import psycopg

    from brain.intake import retract

    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, original_filename, storage_path, sha256, bytes, "
        "origin, provider_item_type) VALUES ('image', 'test', 'slow.png', 'test/slow.png', "
        "'orphan-test-sha', 10, 'clickup', 'attachment') RETURNING id"
    ).fetchone()[0]
    db.commit()

    def slow(conn, ids, kept=None, **_):
        raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")

    monkeypatch.setattr(retract, "_clear_orphan_entities", slow)
    with pytest.raises(psycopg.errors.QueryCanceled), db.transaction():
        retract.retract_or_delete_source_data(db, [str(source_id)], hard_delete=hard_delete)
    assert db.execute(
        "SELECT retracted_at IS NULL FROM cmap.source WHERE id = %s", (source_id,)
    ).fetchone() == (True,)
