"""Spaces wire behavior and byte verification without external services."""

from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

import httpx
import pytest

from brain import storage as storage_module
from brain.config import Settings
from brain.storage import (
    SpacesStorage,
    StorageError,
    StoragePayloadTooLargeError,
    SupabaseStorage,
    get_storage,
)
from brain.storage_migrate import migrate_storage

CMAP_KEY = f"cmap/{uuid4()}/doc.pdf"
OPS_KEY = f"ops/{uuid4()}/sheet.xlsx"


def _storage(handler: httpx.MockTransport | None = None) -> SpacesStorage:
    return SpacesStorage(
        "https://spaces.example.test", "nyc3", "test-bucket", "test-key", "test-secret",
        transport=handler or httpx.MockTransport(lambda _: httpx.Response(200)),
    )


def test_uuid_key_enforcement() -> None:
    storage = _storage()
    for bogus in (
        "../../etc/passwd", f"other/{uuid4()}/doc.pdf", "/"+CMAP_KEY,
        "cmap/bad-uuid/doc.pdf", f"cmap/{uuid4()}/..", f"ops/{uuid4()}/a\\b",
        f"ops/{uuid4()}/nul\x00.pdf", f"ops/{uuid4()}/%2e%2e",
    ):
        with pytest.raises(StorageError):
            storage.upload(bogus, b"", "application/pdf")
    storage.upload(CMAP_KEY, b"", "application/pdf")
    storage.upload(OPS_KEY, b"", "application/octet-stream")


def test_intake_object_keys() -> None:
    digest = sha256(b"document").hexdigest()
    keys = [
        f"clickup/attachments/123/{digest}/report.pdf.extracted.md",
        f"clickup/docs/123/abc-1/abc-2/{digest}.md",
        f"email/files/{digest}/report..pdf",
        f"teams_chat/files/{digest}/sample_1.xlsx",
    ]
    storage = _storage()
    for key in keys:
        storage.upload(key, b"document", "application/octet-stream")
        storage.download(key)
        storage.delete(key)
    for key in (
        f"other/files/{digest}/a.pdf", f"email/files/{digest}/../a.pdf",
        f"clickup/attachments/../{digest}/a.pdf", f"teams_chat/files/{digest}/%2f",
        f"clickup/docs/123/./page/{digest}.md", "email/files/bad/a.pdf",
        f"email/files/{digest}/" + "x" * 1024,
    ):
        with pytest.raises(StorageError):
            storage.download(key)


def test_sigv4_reference_signature(monkeypatch: pytest.MonkeyPatch) -> None:
    class FixedClock:
        @staticmethod
        def now(_tz: object) -> datetime:
            return datetime(2020, 1, 2, 3, 4, 5, tzinfo=UTC)

    monkeypatch.setattr(storage_module, "datetime", FixedClock)

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.raw_path.decode() == (
            "/test-bucket/cmap/12345678-1234-4567-8123-123456789abc/Proof%20file.pdf"
        )
        assert request.headers["authorization"] == (
            "AWS4-HMAC-SHA256 Credential=test-key/20200102/nyc3/s3/aws4_request, "
            "SignedHeaders=content-type;host;x-amz-content-sha256;x-amz-date, "
            "Signature=3285c6a6eae22ab6d6f5b0acc601cde04a89a5d0aa84a5ddca4b101abda2bcfd"
        )
        return httpx.Response(200)

    storage = _storage(httpx.MockTransport(handle))
    storage.upload("cmap/12345678-1234-4567-8123-123456789abc/Proof file.pdf", b"proof", "application/pdf")


def test_signed_requests_and_list_pagination() -> None:
    calls: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        assert request.headers["x-amz-content-sha256"] == sha256(request.content).hexdigest()
        auth = request.headers["authorization"]
        assert auth.startswith("AWS4-HMAC-SHA256 Credential=test-key/")
        assert "/nyc3/s3/aws4_request" in auth
        assert len(auth.rsplit("Signature=", 1)[1]) == 64
        if request.url.params.get("list-type"):
            if request.url.params.get("continuation-token"):
                assert request.url.query.startswith(b"continuation-token=a%2Bb%2F%3D&")
                return httpx.Response(200, text="<ListBucketResult><IsTruncated>false"
                                      "</IsTruncated></ListBucketResult>")
            return httpx.Response(200, text=f'<ListBucketResult xmlns="urn:s3">'
                                  f"<IsTruncated>true</IsTruncated><Contents><Key>{CMAP_KEY}"
                                  "</Key></Contents><NextContinuationToken>a+b/=</NextContinuationToken>"
                                  "</ListBucketResult>")
        assert request.url.path == f"/test-bucket/{CMAP_KEY}"
        return httpx.Response(200, content=b"document")

    storage = _storage(httpx.MockTransport(handle))
    storage.upload(CMAP_KEY, b"document", "application/pdf")
    assert storage.download(CMAP_KEY) == b"document"
    storage.delete(CMAP_KEY)
    assert storage.list("cmap/") == [CMAP_KEY]
    assert [call.method for call in calls] == ["PUT", "GET", "DELETE", "GET", "GET"]
    assert calls[0].headers["content-type"] == "application/pdf"


@pytest.mark.parametrize(("status", "body"), [(404, ""), (400, "<Error><Code>NoSuchKey</Code></Error>")])
def test_missing_object(status: int, body: str) -> None:
    storage = _storage(httpx.MockTransport(lambda _: httpx.Response(status, text=body)))
    with pytest.raises(StorageError) as exc:
        storage.download(CMAP_KEY)
    assert exc.value.status == 404
    storage.delete(CMAP_KEY)


@pytest.mark.parametrize(("status", "body"), [(413, ""), (400, "<Error><Code>EntityTooLarge</Code></Error>")])
def test_large_object(status: int, body: str) -> None:
    storage = _storage(httpx.MockTransport(lambda _: httpx.Response(status, text=body)))
    with pytest.raises(StoragePayloadTooLargeError) as exc:
        storage.upload(CMAP_KEY, b"large", "application/pdf")
    assert exc.value.status == 413


class _MemoryStorage:
    def __init__(self, objects: dict[str, bytes], *, corrupt: bool = False) -> None:
        self.objects = objects
        self.corrupt = corrupt

    def upload(self, key: str, data: bytes, content_type: str) -> None:
        self.objects[key] = b"corrupt" if self.corrupt else data

    def download(self, key: str) -> bytes:
        if key not in self.objects:
            raise StorageError("Missing test object", 404)
        return self.objects[key]

    def list(self, prefix: str) -> list[str]:
        return [key for key in self.objects if key.startswith(prefix)]

    def delete(self, key: str) -> None:
        self.objects.pop(key, None)


def test_migration_verifies_and_skips_identical_keys() -> None:
    source = _MemoryStorage({CMAP_KEY: b"original", OPS_KEY: b"other"})
    destination = _MemoryStorage({})
    manifest = migrate_storage(source, destination, "cmap/")
    assert (manifest.copied, manifest.skipped) == (1, 0)
    assert manifest.objects[0].sha256 == sha256(b"original").hexdigest()
    assert destination.objects == {CMAP_KEY: b"original"}
    again = migrate_storage(source, destination, "cmap/")
    assert (again.copied, again.skipped) == (0, 1)
    with pytest.raises(StorageError, match="SHA-256"):
        migrate_storage(source, _MemoryStorage({}, corrupt=True), "cmap/")


def test_backend_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BRAIN_STORAGE_BACKEND", raising=False)
    settings = Settings(supabase_url="https://storage.example.test", supabase_service_role_key="test")
    assert isinstance(get_storage(settings), SupabaseStorage)
    with pytest.raises(StorageError, match="SPACES_ENDPOINT"):
        get_storage(Settings(brain_storage_backend="spaces", spaces_endpoint=None))
