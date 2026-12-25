"""Restartable OpenAI Batch transport for attachment vision."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

import httpx
from psycopg.types.json import Jsonb

from brain import ai_cost
from brain.config import Settings
from brain.db import get_pool
from brain.llm_batch import (
    OPENAI_BASE_URL,
    OPENAI_RESPONSES_ENDPOINT,
    BatchItem,
    build_responses_batch_jsonl,
    openai_batch_key,
    reconcile_batch_results,
)
from brain.seats import screen_only, stage_model

POLL_SECONDS = 90
_LEGACY_BATCH_MODEL = "gpt-6-luna"


def attachment_model(settings: Settings) -> str:
    """The bare OpenAI id of the POP Admin vision seat, for the Batch API (#1363)."""
    model = (stage_model(settings, "vision") or "").strip()
    if not model:
        if screen_only(settings):
            raise AttachmentBatchError("no vision model is set on POP Admin AI Settings")
        return _LEGACY_BATCH_MODEL
    return model.split("/", 1)[-1]

MAX_BATCH_BYTES = 24_000_000
MAX_SINGLE_REQUEST_BYTES = 68_000_000
CHECKPOINT = "attachment_vision_batch"
_ACTIVE = {"validating", "in_progress", "finalizing", "cancelling"}
_TERMINAL = {"completed", "failed", "expired", "cancelled"}
_current: ContextVar[AttachmentBatch | None] = ContextVar("attachment_batch", default=None)


class AttachmentBatchError(RuntimeError):
    """A batch request could not be recovered or read."""


@dataclass(frozen=True)
class AttachmentReadDeferred:
    """The provider is working while the Oracle worker is free."""


def active_batch() -> AttachmentBatch | None:
    return _current.get()


@contextmanager
def use_batch(batch: AttachmentBatch) -> Iterator[None]:
    token = _current.set(batch)
    try:
        yield
    finally:
        _current.reset(token)


@dataclass
class AttachmentBatch:
    job: dict[str, Any]
    settings: Settings
    requests: dict[str, BatchItem] = field(default_factory=dict)
    optional_requests: set[str] = field(default_factory=set)
    input_bytes: int = 0
    incomplete: bool = False
    collect_only: bool = False

    @property
    def checkpoint(self) -> dict[str, Any]:
        return (self.job.get("payload") or {}).get(CHECKPOINT) or {}

    def _save(self, state: dict[str, Any]) -> bool:
        with get_pool().connection() as conn:
            active = conn.execute(
                "SELECT 1 FROM cmap.source WHERE id = %s AND retracted_at IS NULL FOR SHARE",
                (self.job["payload"]["source_id"],),
            ).fetchone() is not None
            if not active:
                state = {"pending": state["pending"]} if state.get("pending") else {}
            changed = conn.execute(
                "UPDATE cmap.job SET payload = jsonb_set(payload, %s, %s) "
                "WHERE id = %s AND state = 'running' AND started_at = %s",
                ([CHECKPOINT], Jsonb(state), self.job["id"], self.job["started_at"]),
            ).rowcount
            if changed != 1:
                raise AttachmentBatchError("Attachment batch lost its current job claim")
            conn.commit()
        self.job["payload"][CHECKPOINT] = state
        return active

    def _client(self) -> httpx.Client:
        key = openai_batch_key(self.settings)
        if not key:
            raise AttachmentBatchError("OpenAI key is required for attachment Batch")
        return httpx.Client(
            base_url=OPENAI_BASE_URL,
            headers={"Authorization": f"Bearer {key}"},
            timeout=30.0,
        )

    def request(
        self, prompt: str, image_url: str, *, workflow: bool = False, optional: bool = False
    ) -> dict[str, Any] | None:
        """Return a saved result, or prepare the next bounded batch of page images."""
        results = self.checkpoint.get("results", {})
        if self.collect_only and not results:
            return None
        key = hashlib.sha256(
            f"{attachment_model(self.settings)}\0{workflow}\0{prompt}\0{image_url}".encode()
        ).hexdigest()
        if optional and not workflow and key not in results:
            # Separate mixed-page failures from required reads of the same image.
            # Reuse successful results saved under the original key.
            key = hashlib.sha256(f"{key}:optional".encode()).hexdigest()
        result = results.get(key)
        if result is not None and not (self.collect_only and result.get("error")):
            return result
        if self.collect_only:
            return None
        self.incomplete = True
        if key in self.requests:
            return None
        size = len(image_url) + len(prompt.encode()) + 1024
        if size > MAX_SINGLE_REQUEST_BYTES:
            raise AttachmentBatchError("One attachment page exceeds the vision Batch size limit")
        if not self.requests or self.input_bytes + size <= MAX_BATCH_BYTES:
            self.requests[key] = BatchItem(
                key, prompt, reasoning_effort="medium" if workflow else None, image_url=image_url
            )
            if optional or workflow:
                self.optional_requests.add(key)
            self.input_bytes += size
        return None

    def _find_existing(self, client: httpx.Client, pending: dict[str, Any]) -> str | None:
        # A previous claim may have died after the provider accepted this file.
        # Recover by input-file ID before issuing another creation request.
        after = None
        while pending.get("creating"):
            params = {"limit": 100}
            if after:
                params["after"] = after
            listing = client.get("batches", params=params)
            listing.raise_for_status()
            body = listing.json()
            entries = body.get("data", [])
            existing = next((b for b in entries if b.get("input_file_id") == pending["file"]), None)
            if existing:
                return existing["id"]
            if not body.get("has_more") or not entries or (
                entries[-1].get("created_at", 0) < pending["uploaded_at"]
            ):
                break
            after = entries[-1]["id"]
        return None

    def _create(self, client: httpx.Client, pending: dict[str, Any]) -> None:
        batch_id = self._find_existing(client, pending)
        if batch_id is None:
            pending = {**pending, "creating": True}
            if not self._save({**self.checkpoint, "pending": pending}):
                return
            response = client.post(
                "batches",
                json={"input_file_id": pending["file"], "endpoint": OPENAI_RESPONSES_ENDPOINT,
                      "completion_window": "24h", "metadata": {"purpose": "oracle-attachment-vision"}},
            )
            response.raise_for_status()
            batch_id = response.json()["id"]
        self._save({**self.checkpoint, "pending": {**pending, "id": batch_id}})

    def abandon(self) -> bool:
        """Clear a deleted source's provider files without submitting or reading it."""
        pending = self.checkpoint.get("pending")
        if pending is None:
            return True
        with self._client() as client:
            batch_id = pending.get("id") or self._find_existing(client, pending)
            files = [pending["file"]]
            if batch_id:
                response = client.get(f"batches/{batch_id}")
                if response.status_code != 404:
                    response.raise_for_status()
                    batch = response.json()
                    if batch["status"] in _ACTIVE:
                        if batch["status"] != "cancelling":
                            client.post(f"batches/{batch_id}/cancel").raise_for_status()
                        self._save({"pending": {**pending, "id": batch_id}})
                        return False
                    files.extend([batch.get("output_file_id"), batch.get("error_file_id")])
            for file_id in files:
                if file_id:
                    deleted = client.delete(f"files/{file_id}")
                    if deleted.status_code != 404:
                        deleted.raise_for_status()
            self._save({})
        return True

    def collect(self, parse: Callable[[str], dict[str, Any]]) -> bool | None:
        """Poll once. False defers the read, and None stops it for an inactive source."""
        pending = self.checkpoint.get("pending")
        if pending is None:
            return True
        with self._client() as client:
            if "id" not in pending:
                if not self.collect_only:
                    self._create(client, pending)
                    return False
                batch_id = self._find_existing(client, pending)
                if batch_id is None:
                    deleted = client.delete(f"files/{pending['file']}")
                    if deleted.status_code != 404:
                        deleted.raise_for_status()
                    results = self.checkpoint.get("results", {})
                    return True if self._save({"results": results}) else None
                pending = {**pending, "id": batch_id}
                if not self._save({**self.checkpoint, "pending": pending}):
                    return None
            response = client.get(f"batches/{pending['id']}")
            response.raise_for_status()
            batch = response.json()
            status = batch["status"]
            if status in _ACTIVE:
                return False
            if status not in _TERMINAL:
                raise AttachmentBatchError("Unrecognized attachment vision Batch status")
            files = [batch.get("output_file_id"), batch.get("error_file_id")]
            rows = []
            for file_id in files:
                if file_id:
                    download = client.get(f"files/{file_id}/content")
                    download.raise_for_status()
                    rows.extend(json.loads(line) for line in download.text.splitlines() if line.strip())
            ids = pending["requests"]
            present = {row.get("custom_id") for row in rows}
            if status == "completed" or rows:
                recovered = reconcile_batch_results(
                    [key for key in ids if key in present],
                    [row for row in rows if row.get("response") is not None],
                    [row for row in rows if row.get("response") is None],
                    parse=parse,
                )
            else:
                recovered = {}
            errors = {}
            for row in rows:
                body = (row.get("response") or {}).get("body") or {}
                error = row.get("error") or body.get("error") or {}
                if isinstance(error, dict) and (
                    error.get("code") == "insufficient_quota"
                    or "no credits remaining" in str(error.get("message", "")).lower()
                ):
                    errors[row["custom_id"]] = "Luna Batch: OpenAI reported no credits remaining"
            results = dict(self.checkpoint.get("results", {}))
            optional = set(pending.get("optional_requests", ()))
            unsuccessful = []
            missing_page_error = "Luna Batch did not complete every attachment page"
            for key in ids:
                item = recovered.get(key)
                if item is not None and item.status == "ok":
                    results[key] = {"payload": item.payload, "usage": item.usage}
                elif self.collect_only:
                    continue
                elif key in optional:
                    error = errors.get(key) or (item.error if item is not None else None)
                    results[key] = {"error": error or missing_page_error}
                else:
                    unsuccessful.append(key)
            # Commit page results before deleting files, so retries never repay for these pages.
            active = self._save({"results": results})
            # Saved once: a lost claim raised above, so a second reader never gets here.
            ai_cost.record_batch_rows(
                rows, model=attachment_model(self.settings), stage="vision"
            )
            for file_id in (pending["file"], *files):
                if file_id:
                    try:
                        client.delete(f"files/{file_id}")
                    except httpx.HTTPError:
                        pass
        if not active:
            return None
        if unsuccessful:
            raise AttachmentBatchError(
                next((errors[key] for key in unsuccessful if key in errors), missing_page_error)
            )
        return True

    def submit(self) -> None:
        if not self.requests:
            raise AttachmentBatchError("No attachment page fit in the Batch")
        data = build_responses_batch_jsonl(attachment_model(self.settings), list(self.requests.values()))
        if len(data) > MAX_SINGLE_REQUEST_BYTES:
            raise AttachmentBatchError("Attachment vision Batch exceeded its size limit")
        with self._client() as client:
            response = client.post(
                "files", data={"purpose": "batch"},
                files={"file": ("oracle-attachment-vision.jsonl", data, "application/jsonl")},
            )
            response.raise_for_status()
            upload = response.json()
            pending = {"file": upload["id"], "uploaded_at": upload["created_at"],
                       "requests": list(self.requests)}
            if self.optional_requests:
                pending["optional_requests"] = sorted(self.optional_requests)
            if self._save({**self.checkpoint, "pending": pending}):
                self._create(client, pending)
