"""No user reads raw mail (owner ruling 2026-12-13, B1 of #768).

Albert: "users should not see mailboxes or individual emails. they're
supposed to be able to interact with the 'Brain' of the system."

Every JSON response of the brain API passes through ``redact_mail``: any
object that points at an email source (by ``source_id``, ``chunk_id``, or a
source row's ``id``) loses its raw fields (quotes, text, titles, paths, links,
addresses) and keeps a non-raw reference: system, date and what the Brain
established. The Brain itself still uses mail through the service path; the
independent auditor reads originals only through its private evidence path.
"""

from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from anyio import CapacityLimiter
from anyio.to_thread import run_sync
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

RAW_KEYS = frozenset(
    {
        "quote",
        "quotes",
        "text",
        "body",
        "body_text",
        "excerpt",
        "snippet",
        "passage",
        "passages",
        "title",
        "original_filename",
        "storage_path",
        "external_ref",
        "url",
        "link",
        "href",
        "download_url",
        "author_ref",
        "sender",
        "from",
        "to",
        "cc",
        "subject",
        "mailbox",
        "raw",
    }
)
KEEP_KEYS = frozenset({"finding", "fact", "claim", "established"})
DATE_KEYS = ("effective_date", "sent_at", "date", "created_at", "observed_at")


def _walk(node: Any, sources: set[str], chunks: set[str]) -> None:
    if isinstance(node, dict):
        for k in ("source_id", "supersedes_source_id"):
            if isinstance(node.get(k), str):
                sources.add(node[k])
        if isinstance(node.get("chunk_id"), str):
            chunks.add(node["chunk_id"])
        if isinstance(node.get("id"), str):
            sources.add(node["id"])
        ids = node.get("source_ids")
        if isinstance(ids, list):
            sources.update(v for v in ids if isinstance(v, str))
        for v in node.values():
            _walk(v, sources, chunks)
    elif isinstance(node, list):
        for v in node:
            _walk(v, sources, chunks)


def _is_uuid(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def email_ids(
    conn: Any, sources: set[str], chunks: set[str]
) -> tuple[set[str], set[str]]:
    """(email source ids, email chunk ids) among the given ids; invalid ids ignored."""
    src = [s for s in sources if _is_uuid(s)]
    chk = [c for c in chunks if _is_uuid(c)]
    if not src and not chk:
        return set(), set()
    # Typed uuid arrays keep both lookups on their primary-key indexes.
    rows = conn.execute(
        "SELECT s.id::text, NULL FROM cmap.source s WHERE s.id = ANY(%s::uuid[]) "
        "AND s.origin = 'email' "
        "UNION ALL SELECT c.source_id::text, c.id::text FROM cmap.chunk c "
        "JOIN cmap.source s ON s.id = c.source_id WHERE c.id = ANY(%s::uuid[]) "
        "AND s.origin = 'email'",
        (src, chk),
    ).fetchall()
    return {r[0] for r in rows}, {r[1] for r in rows if r[1]}


def _redact(node: Any, mail_src: set[str], mail_chunks: set[str]) -> Any:
    if isinstance(node, list):
        return [_redact(v, mail_src, mail_chunks) for v in node]
    if not isinstance(node, dict):
        return node
    hit = (
        node.get("source_id") in mail_src
        or node.get("chunk_id") in mail_chunks
        or (node.get("id") in mail_src and "source_id" not in node)
    )
    if hit:
        out = {k: v for k, v in node.items() if k not in RAW_KEYS}
        ref = {"system": "email"}
        for k in DATE_KEYS:
            if node.get(k):
                ref["date"] = node[k]
                break
        for k in KEEP_KEYS:
            if node.get(k):
                ref["established"] = node[k]
                break
        out["reference"] = ref
        out["raw_withheld"] = True
        return {k: _redact(v, mail_src, mail_chunks) for k, v in out.items()}
    return {k: _redact(v, mail_src, mail_chunks) for k, v in node.items()}


def redact_mail(conn: Any, payload: Any) -> Any:
    sources: set[str] = set()
    chunks: set[str] = set()
    _walk(payload, sources, chunks)
    mail_src, mail_chunks = email_ids(conn, sources, chunks)
    if not mail_src and not mail_chunks:
        return payload
    return _redact(payload, mail_src, mail_chunks)


class MailPrivacyMiddleware(BaseHTTPMiddleware):
    """Apply ``redact_mail`` to every JSON response. Fail closed on error."""

    def __init__(self, app: Any) -> None:
        super().__init__(app)
        # Rights checks must not consume the worker slots used by /health.
        self._rights_limiter = CapacityLimiter(40)

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        from brain.db import get_pool
        from brain.intake.mail_copies import current_rights_version, result_publishable

        def unavailable() -> Response:
            return Response(
                json.dumps({"detail": "evidence temporarily unavailable"}),
                status_code=503,
                media_type="application/json",
            )

        if request is not None and request.url.path == "/health":
            # Liveness carries no evidence; it must not wait on the rights check.
            return await call_next(request)

        def rights_version() -> int:
            with get_pool().connection() as conn:
                return current_rights_version(conn)

        def screen(payload: Any) -> Any:
            with get_pool().connection() as conn:
                payload = redact_mail(conn, payload)
                return payload if result_publishable(conn, built_at) else None

        try:
            # Blocking database work runs off the event loop.
            built_at = await run_sync(rights_version, limiter=self._rights_limiter)
        except Exception:  # noqa: BLE001 - never publish evidence with unknown rights
            return unavailable()
        response = await call_next(request)
        if "application/json" not in response.headers.get("content-type", ""):
            return response
        body = b"".join([chunk async for chunk in response.body_iterator])
        headers = {
            k: v for k, v in response.headers.items() if k.lower() != "content-length"
        }
        try:
            payload = await run_sync(screen, json.loads(body), limiter=self._rights_limiter)
            if payload is None:
                return unavailable()
            body = json.dumps(payload).encode("utf-8")
        except ValueError:
            pass  # not JSON after all: no source references to redact
        except Exception:  # noqa: BLE001 - never leak raw mail when the check fails
            return unavailable()
        return Response(body, status_code=response.status_code, headers=headers)
