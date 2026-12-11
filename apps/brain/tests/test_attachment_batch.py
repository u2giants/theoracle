"""Attachment vision uses asynchronous Luna Batch, including its workflow pass."""
import json

import httpx
from PIL import Image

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


def test_partial_results_only_resubmit_missing_pages(monkeypatch):
    import pytest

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
            return httpx.Response(200, json={"status": "expired", "output_file_id": "file_output"})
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
    with pytest.raises(attachment_batch.AttachmentBatchError, match="did not complete"):
        batch.collect(vision.parse_visual_json)
    resumed = attachment_batch.AttachmentBatch(job, Settings())
    assert resumed.request("Return JSON", "data:image/png;base64,first")["payload"] == {"page_text": "saved"}
    assert resumed.request("Return JSON", "data:image/png;base64,second") is None
    assert list(resumed.requests) == [second]
