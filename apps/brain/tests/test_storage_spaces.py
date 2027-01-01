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
OBJECT_UUID = "12345678-1234-4567-8123-123456789abc"
LEGACY_UUID = "abcdef01-2345-6789-abcd-ef0123456789"
FILE_DIGEST = "ab" * 32
CLICKUP_DOC_PARENT = "clickup/docs/12345/doc-A/page_B"


def _storage(handler: httpx.MockTransport | None = None) -> SpacesStorage:
    return SpacesStorage(
        "https://spaces.example.test", "nyc3", "test-bucket", "test-key", "test-secret",
        transport=handler or httpx.MockTransport(lambda _: httpx.Response(200)),
    )


@pytest.mark.parametrize("parent", [
    f"cmap/{OBJECT_UUID}",
    f"ops/{OBJECT_UUID.upper()}",
    f"admin/{OBJECT_UUID}",
    f"email/files/{FILE_DIGEST}",
    f"teams_chat/files/{FILE_DIGEST}",
    f"clickup/attachments/12345/{FILE_DIGEST}",
    CLICKUP_DOC_PARENT,
    f"{LEGACY_UUID}/{OBJECT_UUID}",
])
def test_supported_namespaces_and_url_encoding(parent: str) -> None:
    filename = "样品 (A) [B] & # %2e%2e ' ~ = $.v1..pdf"
    encoded = (
        "%E6%A0%B7%E5%93%81%20%28A%29%20%5BB%5D%20%26%20%23%20"
        "%252e%252e%20%27%20~%20%3D%20%24.v1..pdf"
    )

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.raw_path == f"/test-bucket/{parent}/{encoded}".encode("ascii")
        return httpx.Response(200, content=b"attachment")

    storage = _storage(httpx.MockTransport(handle))
    assert storage.download(f"{parent}/{filename}") == b"attachment"


def test_upload_clickup_doc_version() -> None:
    key = f"{CLICKUP_DOC_PARENT}/{FILE_DIGEST}.md"

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/test-bucket/{key}"
        return httpx.Response(200)

    _storage(httpx.MockTransport(handle)).upload(key, b"# Fixture", "text/markdown")


@pytest.mark.parametrize("key", [
    "../../etc/passwd",
    "etc/passwd",
    f"secret/{OBJECT_UUID}/a.txt",
    f"/{CMAP_KEY}",
    f"{CMAP_KEY}/",
    f"cmap//{OBJECT_UUID}/a.txt",
    f"cmap/{OBJECT_UUID}/a/b.txt",
    f"cmap/{OBJECT_UUID}/",
    f"cmap/{OBJECT_UUID}/.",
    f"cmap/{OBJECT_UUID}/..",
    f"cmap/{OBJECT_UUID}/../a.txt",
    "cmap/./a.txt",
    "cmap/../a.txt",
    f"ops/{OBJECT_UUID}/a\\b.txt",
    f"ops/{OBJECT_UUID}/nul\x00.pdf",
    f"ops/{OBJECT_UUID}/tab\t.pdf",
    f"ops/{OBJECT_UUID}/del\x7f.pdf",
    f"ops/{OBJECT_UUID}/invalid\ud800.pdf",
    "cmap/bad-uuid/a.txt",
    f"admin/{OBJECT_UUID.replace('-', '')}/a.txt",
    f"admin/{{{OBJECT_UUID}}}/a.txt",
    f"{LEGACY_UUID}/bad-uuid/a.txt",
    f"email/other/{FILE_DIGEST}/a.txt",
    f"email/files/{FILE_DIGEST[:-1]}/a.txt",
    f"teams_chat/files/{FILE_DIGEST.upper()}/a.txt",
    f"teams_chat/files/{'g' * 64}/a.txt",
    f"clickup/attachments/12a/{FILE_DIGEST}/a.txt",
    f"clickup/attachments/１２/{FILE_DIGEST}/a.txt",
    f"clickup/attachments/123/{FILE_DIGEST}0/a.txt",
    f"clickup/docs/../doc-A/page_B/{FILE_DIGEST}.md",
    f"clickup/docs/12345/./page_B/{FILE_DIGEST}.md",
    f"clickup/docs/12345/doc-A/%2e%2e/{FILE_DIGEST}.md",
    f"clickup/docs/12345//page_B/{FILE_DIGEST}.md",
    f"clickup/docs/12345/doc-A/page/B/{FILE_DIGEST}.md",
    f"{CLICKUP_DOC_PARENT}/",
    f"{CLICKUP_DOC_PARENT}/..",
    f"{CLICKUP_DOC_PARENT}/file\\name.md",
    f"{CLICKUP_DOC_PARENT}/file\x00.md",
])
def test_uuid_key_enforcement(key: str) -> None:
    def refuse_request(request: httpx.Request) -> httpx.Response:
        pytest.fail(f"Invalid key reached the transport: {request.url}")

    storage = _storage(httpx.MockTransport(refuse_request))
    with pytest.raises(StorageError):
        storage.upload(key, b"", "application/pdf")


def test_utf8_key_size_limit() -> None:
    storage = _storage()
    prefix = f"ops/{OBJECT_UUID}/"
    key = prefix + "é" * ((1024 - len(prefix)) // 2) + "a"
    assert len(key.encode("utf-8")) == 1024
    storage.download(key)
    with pytest.raises(StorageError):
        storage.download(key + "a")


def test_sigv4_reference_signature(monkeypatch: pytest.MonkeyPatch) -> None:
    class FixedClock:
        @staticmethod
        def now(_tz: object) -> datetime:
            return datetime(2020, 1, 2, 3, 4, 5, tzinfo=UTC)

    monkeypatch.setattr(storage_module, "datetime", FixedClock)

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.raw_path.decode() == (
            f"/test-bucket/cmap/{OBJECT_UUID}/Proof%20file.pdf"
        )
        assert request.headers["authorization"] == (
            "AWS4-HMAC-SHA256 Credential=test-key/20200102/nyc3/s3/aws4_request, "
            "SignedHeaders=content-type;host;x-amz-content-sha256;x-amz-date, "
            "Signature=3285c6a6eae22ab6d6f5b0acc601cde04a89a5d0aa84a5ddca4b101abda2bcfd"
        )
        return httpx.Response(200)

    storage = _storage(httpx.MockTransport(handle))
    storage.upload(f"cmap/{OBJECT_UUID}/Proof file.pdf", b"proof", "application/pdf")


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
