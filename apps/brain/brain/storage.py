"""Document storage access for the brain service.

The storage bucket is ``company_documents`` (plan §2); intake uses UUID keys for sources
and content digests for ClickUp documents and message attachments.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from typing import Any, Protocol
from urllib.parse import quote
from uuid import UUID

import httpx

from brain.config import Settings, get_settings

BUCKET_COMPANY_DOCUMENTS = "company_documents"


class StorageError(RuntimeError):
    """Raised when the storage service refuses an operation.

    ``status`` is 404 only when the object itself is missing.
    """

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class StoragePayloadTooLargeError(StorageError):
    """Raised when an uploaded object exceeds storage size limits (HTTP 413)."""


def _error_status(response: httpx.Response) -> int | None:
    """The refusal's status; Supabase reports a missing object as 400 with "404" in the body."""
    try:
        body = response.json()
    except ValueError:
        body = None
    body = body if isinstance(body, dict) else {}
    if response.status_code != 404 and str(body.get("statusCode")) != "404":
        return response.status_code
    # Any other 404 (a missing bucket, a wrong address) says nothing about the object.
    return 404 if str(body.get("message")).lower() == "object not found" else None


class StorageClient(Protocol):
    """The storage operations source intake needs."""

    def upload(self, key: str, data: bytes, content_type: str) -> None:
        """Store ``data`` under ``key``."""

    def download(self, key: str) -> bytes:
        """Return the bytes stored under ``key``."""

    def delete(self, key: str) -> None:
        """Remove ``key`` (missing keys are not an error)."""

    def list(self, prefix: str) -> list[str]:
        """Return every key under ``prefix``."""


class SupabaseStorage:
    """StorageClient talking to the Supabase Storage REST API."""

    def __init__(self, base_url: str, service_role_key: str, bucket: str) -> None:
        self._base_url = base_url.rstrip("/")
        self._bucket = bucket
        self._client = httpx.Client(
            base_url=self._base_url,
            headers={"Authorization": f"Bearer {service_role_key}"},
            # Supabase Storage occasionally stalls past 60 s behind Cloudflare;
            # a short connect budget but a patient read (see the 2026-11-04
            # intake timeout that lost a Teams contribution).
            timeout=httpx.Timeout(180.0, connect=30.0),
        )

    def upload(self, key: str, data: bytes, content_type: str) -> None:
        response = self._client.post(
            f"/storage/v1/object/{self._bucket}/{key}",
            content=data,
            headers={"Content-Type": content_type, "x-upsert": "true"},
        )
        if response.status_code not in (200, 201):
            body_preview = response.text[:200]
            low = body_preview.lower()
            err_cls = (
                StoragePayloadTooLargeError
                if response.status_code == 413
                or "maximum allowed size" in low
                or "payload too large" in low
                else StorageError
            )
            raise err_cls(
                f"storage upload failed for {key}: "
                f"{response.status_code} {body_preview}",
                _error_status(response),
            )

    def download(self, key: str) -> bytes:
        response = self._client.get(f"/storage/v1/object/{self._bucket}/{key}")
        if response.status_code != 200:
            raise StorageError(
                f"storage download failed for {key}: "
                f"{response.status_code} {response.text[:200]}",
                _error_status(response),
            )
        return response.content

    def delete(self, key: str) -> None:
        response = self._client.delete(f"/storage/v1/object/{self._bucket}/{key}")
        if response.status_code not in (200, 204, 404):
            raise StorageError(
                f"storage delete failed for {key}: "
                f"{response.status_code} {response.text[:200]}",
                _error_status(response),
            )

    def list(self, prefix: str) -> list[str]:
        """Return every file key under ``prefix``, walking sub-folders."""
        keys: list[str] = []
        self._list_level(prefix, keys)
        return keys

    def _list_level(self, prefix: str, keys: list[str]) -> None:
        offset = 0
        page_limit = 100
        while True:
            response = self._client.post(
                f"/storage/v1/object/list/{self._bucket}",
                json={
                    "prefix": prefix,
                    "limit": page_limit,
                    "offset": offset,
                    "sortBy": {"column": "name", "order": "asc"},
                },
            )
            if response.status_code != 200:
                raise StorageError(
                    f"storage list failed for {prefix}: "
                    f"{response.status_code} {response.text[:200]}",
                    _error_status(response),
                )
            page: list[dict[str, Any]] = response.json()
            for entry in page:
                name = entry.get("name")
                if not isinstance(name, str) or not name:
                    continue
                key = f"{prefix}{name}" if prefix else name
                if entry.get("id") is None:
                    self._list_level(f"{key}/", keys)
                else:
                    keys.append(key)
            if len(page) < page_limit:
                return
            offset += page_limit


def _validate_object_key(key: str) -> None:
    if len(key.encode("utf-8")) > 1024:
        raise StorageError("Spaces object key exceeds 1024 bytes")
    # Preserve the exact content-addressed keys written by intake, including
    # extracted PDFs. No variable segment can introduce a directory.
    if re.fullmatch(
        r"(?:(?:clickup/attachments/[A-Za-z0-9_-]+|(?:email|teams_chat)/files)"
        r"/[0-9a-f]{64}/[A-Za-z0-9-][A-Za-z0-9._-]*"
        r"|clickup/docs/(?:[A-Za-z0-9_-]+/){3}[0-9a-f]{64}\.md)",
        key,
    ):
        return
    parts = key.split("/")
    if (
        len(parts) != 3
        or parts[0] not in {"cmap", "ops"}
        or ".." in key
        or parts[2] == "."
        or not re.fullmatch(r"[\w .()@+,!\-]+", parts[2])
    ):
        raise StorageError("Spaces requires a namespace, UUID and safe filename")
    try:
        if str(UUID(parts[1])) != parts[1].lower():
            raise ValueError
    except ValueError:
        raise StorageError("Spaces requires a canonical UUID in the object key") from None


class SpacesStorage(StorageClient):
    """S3-compatible document storage using AWS Signature Version 4."""

    def __init__(
        self,
        endpoint: str,
        region: str,
        bucket: str,
        access_key_id: str,
        secret_access_key: str,
        *,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        try:
            url = httpx.URL(endpoint)
        except httpx.InvalidURL:
            raise StorageError("Invalid SPACES_ENDPOINT") from None
        if (
            url.scheme != "https" or not url.host or url.userinfo
            or url.raw_path != b"/" or url.fragment
        ):
            raise StorageError("SPACES_ENDPOINT must be an HTTPS origin")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket):
            raise StorageError("Invalid SPACES_BUCKET")
        self._endpoint = str(url).rstrip("/")
        self._host = url.netloc.decode("ascii")
        self._bucket = bucket
        self._region = region
        self._access_key_id = access_key_id
        self._secret_access_key = secret_access_key
        self._client = httpx.Client(
            timeout=httpx.Timeout(180.0, connect=30.0), transport=transport
        )

    def _request(
        self,
        method: str,
        key: str | None = None,
        *,
        params: dict[str, str] | None = None,
        data: bytes = b"",
        content_type: str | None = None,
    ) -> httpx.Response:
        path = f"/{self._bucket}"
        if key is not None:
            _validate_object_key(key)
            path += "/" + quote(key, safe="/")
        query = "&".join(
            f"{name}={value}"
            for name, value in sorted(
                (quote(name, safe=""), quote(value, safe=""))
                for name, value in (params or {}).items()
            )
        )
        now = datetime.now(UTC)
        date = now.strftime("%Y%m%d")
        timestamp = now.strftime("%Y%m%dT%H%M%SZ")
        digest = hashlib.sha256(data).hexdigest()
        headers = {
            "host": self._host,
            "x-amz-content-sha256": digest,
            "x-amz-date": timestamp,
        }
        if content_type is not None:
            headers["content-type"] = content_type
        signed_headers = ";".join(sorted(headers))
        canonical_headers = "".join(
            f"{name}:{' '.join(headers[name].split())}\n" for name in sorted(headers)
        )
        canonical = "\n".join(
            (method, path, query, canonical_headers, signed_headers, digest)
        )
        scope = f"{date}/{self._region}/s3/aws4_request"
        to_sign = "\n".join(
            ("AWS4-HMAC-SHA256", timestamp, scope,
             hashlib.sha256(canonical.encode()).hexdigest())
        )
        signing_key = f"AWS4{self._secret_access_key}".encode()
        for part in (date, self._region, "s3", "aws4_request"):
            signing_key = hmac.digest(signing_key, part.encode(), "sha256")
        signature = hmac.digest(signing_key, to_sign.encode(), "sha256").hex()
        headers["authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={self._access_key_id}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )
        url = f"{self._endpoint}{path}" + (f"?{query}" if query else "")
        try:
            response = self._client.request(method, url, headers=headers, content=data)
        except httpx.RequestError as exc:
            raise StorageError(f"Spaces {method} request failed ({type(exc).__name__})") from None
        if response.is_success:
            return response
        try:
            code = ET.fromstring(response.content).findtext("{*}Code")
        except ET.ParseError:
            code = None
        status = response.status_code
        if status == 413 or code == "EntityTooLarge":
            raise StoragePayloadTooLargeError("Spaces payload is too large", 413)
        if key is not None and code != "NoSuchBucket" and (status == 404 or code == "NoSuchKey"):
            if method == "DELETE":
                return response
            raise StorageError("Spaces object not found", 404)
        raise StorageError(f"Spaces {method} failed (HTTP {status})", status if status != 404 else None)

    def upload(self, key: str, data: bytes, content_type: str) -> None:
        self._request("PUT", key, data=data, content_type=content_type)

    def download(self, key: str) -> bytes:
        return self._request("GET", key).content

    def delete(self, key: str) -> None:
        self._request("DELETE", key)

    def list(self, prefix: str) -> list[str]:
        params = {"list-type": "2", "prefix": prefix}
        keys: list[str] = []
        seen_tokens: set[str] = set()
        while True:
            response = self._request("GET", params=params)
            try:
                page = ET.fromstring(response.content)
            except ET.ParseError:
                raise StorageError("Spaces returned an invalid object listing") from None
            truncated = page.findtext("{*}IsTruncated")
            page_keys = [entry.findtext("{*}Key", "") for entry in page.findall("{*}Contents")]
            if (
                page.tag.split("}")[-1] != "ListBucketResult"
                or truncated not in {"true", "false"}
                or any(not key or not key.startswith(prefix) for key in page_keys)
            ):
                raise StorageError("Spaces returned an invalid object listing")
            keys.extend(page_keys)
            if truncated == "false":
                return keys
            token = page.findtext("{*}NextContinuationToken")
            if not token or token in seen_tokens:
                raise StorageError("Spaces returned invalid listing pagination")
            seen_tokens.add(token)
            params["continuation-token"] = token


def get_storage(settings: Settings | None = None) -> StorageClient:
    """Return the process storage client."""
    cfg = settings if settings is not None else get_settings()
    if cfg.brain_storage_backend == "spaces":
        if not (
            cfg.spaces_endpoint and cfg.spaces_bucket
            and cfg.spaces_access_key_id and cfg.spaces_secret_access_key
        ):
            raise StorageError(
                "SPACES_ENDPOINT, SPACES_BUCKET, SPACES_ACCESS_KEY_ID and "
                "SPACES_SECRET_ACCESS_KEY must be set"
            )
        return SpacesStorage(
            cfg.spaces_endpoint, cfg.spaces_region, cfg.spaces_bucket,
            cfg.spaces_access_key_id, cfg.spaces_secret_access_key,
        )
    if cfg.supabase_url is None or cfg.supabase_service_role_key is None:
        raise StorageError("SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY must be set")
    return SupabaseStorage(
        cfg.supabase_url,
        cfg.supabase_service_role_key,
        BUCKET_COMPANY_DOCUMENTS,
    )
