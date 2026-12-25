"""No user reads raw mail or a private ClickUp space (owner rulings).

Mail: 2026-12-13, B1 of #768. Tasks of a private ClickUp space and their files:
2026-12-24, #2053, "Company-wide, like email".

Albert: "users should not see mailboxes or individual emails. they're
supposed to be able to interact with the 'Brain' of the system."

Every JSON response of the brain API passes through ``redact_mail``: any
object that points at such a source (by ``source_id``, ``chunk_id``, or a
source row's ``id``) loses its raw fields (quotes, text, titles, paths, links,
addresses) and keeps a non-raw reference: system, date and what the Brain
established. The Brain itself still uses mail through the service path; the
independent auditor reads originals only through its private evidence path.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from uuid import UUID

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
        "source_title",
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
        for k in ("source_id", "supersedes_source_id", "source_a_id", "source_b_id"):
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


_IN_OPEN_SPACE = (
    "EXISTS (SELECT 1 FROM cmap.intake_item h, known k WHERE h.origin = 'clickup' "
    "AND h.external_id = 'task:' || {task} || ':header' "
    "AND k.spaces->>(h.raw->'space'->>'id') = 'false')"
)
# A task thread (it has no provider item), or a file some task carries, unless
# the task's space is known to be open: not knowing is a reason to withhold.
_WITHHELD = (
    "(s.origin = 'email' OR (s.origin = 'clickup' AND ("
    "(s.provider_item_type IS NULL AND NOT "
    + _IN_OPEN_SPACE.format(task="s.external_ref")
    + ") OR EXISTS (SELECT 1 FROM cmap.source_parent_link l "
    "WHERE l.source_id = s.id AND l.origin = 'clickup' AND l.retracted_at IS NULL "
    "AND l.locator->>'task_id' IS NOT NULL AND NOT "
    + _IN_OPEN_SPACE.format(task="(l.locator->>'task_id')")
    + "))))"
)
_PLACEHOLDER = {"email": "Email", "clickup": "ClickUp task"}


def withheld_ids(
    conn: Any, sources: set[str], chunks: set[str]
) -> tuple[dict[str, str], dict[str, str]]:
    """Source and chunk ids whose raw text nobody may read, with their system."""
    src = [s for s in sources if _is_uuid(s)]
    chk = [c for c in chunks if _is_uuid(c)]
    if not src and not chk:
        return {}, {}
    # Typed uuid arrays keep both lookups on their primary-key indexes.
    rows = conn.execute(
        "WITH known AS (SELECT cursor->'clickup_spaces' AS spaces "
        "FROM cmap.connector_state WHERE origin = 'clickup') "
        "SELECT s.id::text, NULL, s.origin FROM cmap.source s "
        f"WHERE s.id = ANY(%s::uuid[]) AND {_WITHHELD} "
        "UNION ALL SELECT c.source_id::text, c.id::text, s.origin FROM cmap.chunk c "
        "JOIN cmap.source s ON s.id = c.source_id WHERE c.id = ANY(%s::uuid[]) "
        f"AND {_WITHHELD}",
        (src, chk),
    ).fetchall()
    return {r[0]: r[2] for r in rows}, {r[1]: r[2] for r in rows if r[1]}


def _redact(node: Any, mail_src: dict[str, str], mail_chunks: dict[str, str]) -> Any:
    if isinstance(node, list):
        return [_redact(v, mail_src, mail_chunks) for v in node]
    if not isinstance(node, dict):
        return node
    system = _system(node, mail_src, mail_chunks)
    if system is not None:
        out = {k: v for k, v in node.items() if k not in RAW_KEYS}
        ref = {"system": system}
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
    out = {k: _redact(v, mail_src, mail_chunks) for k, v in node.items()}
    for side in ("a", "b"):
        # The two sides of a disagreement carry only their titles.
        system = mail_src.get(str(node.get(f"source_{side}_id")))
        if system is not None:
            out[f"source_{side}_title"] = _PLACEHOLDER[system]
    return out


def _system(
    node: dict[str, Any], mail_src: dict[str, str], mail_chunks: dict[str, str]
) -> str | None:
    """The withheld system this object points at, if any."""
    keys = [(mail_src, "source_id"), (mail_chunks, "chunk_id")]
    if "source_id" not in node:
        keys.append((mail_src, "id"))
    for ids, key in keys:
        value = node.get(key)
        if isinstance(value, str) and value in ids:
            return ids[value]
    return None


def redact_mail(conn: Any, payload: Any) -> Any:
    sources: set[str] = set()
    chunks: set[str] = set()
    _walk(payload, sources, chunks)
    mail_src, mail_chunks = withheld_ids(conn, sources, chunks)
    if not mail_src and not mail_chunks:
        return payload
    return _redact(payload, mail_src, mail_chunks)


class MailPrivacyMiddleware(BaseHTTPMiddleware):
    """Apply ``redact_mail`` to every JSON response. Fail closed on error."""

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        from brain.db import page_connections

        # Endpoint threads copy this context, so the whole request is covered.
        with page_connections():
            return await self._screened(request, call_next)

    async def _screened(self, request: Request, call_next: Any) -> Response:
        from brain.db import get_pool, question_connections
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

        # Questions pass here too, so these short checks use their connections: slow
        # pages holding all of their own must not delay or refuse a question.
        def rights_version() -> int:
            with question_connections(), get_pool().connection() as conn:
                return current_rights_version(conn)

        def screen(payload: Any) -> Any:
            with question_connections(), get_pool().connection() as conn:
                payload = redact_mail(conn, payload)
                return payload if result_publishable(conn, built_at) else None

        try:
            # Keep rights waits off the AnyIO workers used by the sync health route.
            built_at = await asyncio.to_thread(rights_version)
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
            payload = await asyncio.to_thread(screen, json.loads(body))
            if payload is None:
                return unavailable()
            body = json.dumps(payload).encode("utf-8")
        except ValueError:
            pass  # not JSON after all: no source references to redact
        except Exception:  # noqa: BLE001 - never leak raw mail when the check fails
            return unavailable()
        return Response(body, status_code=response.status_code, headers=headers)
