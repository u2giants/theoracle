"""No user reads raw mail, Teams chat or a private ClickUp space (owner rulings).

Mail: 2026-12-13, B1 of #768. Tasks of a private ClickUp space and their files:
2026-12-24, #2053, "Company-wide, like email". Teams chat messages and the files
shared in them: 2026-12-24, #2080 (Q65), "Like email". Teams calls: 2026-12-24,
Q115. Hand uploads have no ``origin`` and keep their own rule.

Albert: "users should not see mailboxes or individual emails. they're
supposed to be able to interact with the 'Brain' of the system."

Every JSON response of the brain API passes through ``redact_mail``: any
object that points at such a source (by ``source_id``, ``chunk_id``, or a
source row's ``id``) loses its raw fields (quotes, text, titles, paths, links,
addresses) and keeps a non-raw reference: system, date and what the Brain
established. An answer's own prose is kept from copying them earlier, in
``answer.answer._verify_support``. The Brain itself still uses mail through the service path; the
independent auditor reads originals only through its private evidence path.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from contextvars import ContextVar
from typing import Any
from uuid import UUID

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

logger = logging.getLogger(__name__)

# The rights version the response in hand is checked against. One dict per
# request, set by the middleware and shared with the thread that answers.
_REQUEST: ContextVar[dict[str, int] | None] = ContextVar("rights", default=None)
# A second try takes as long as the first, and the web app gives up at 300 s.
ASK_AGAIN_WITHIN_S = 120.0
NOT_SHOWN = (
    "Some company records changed while this was being prepared, so it was not "
    "shown. Please try again."
)
NOT_CHECKED = "This could not be checked, so it was not shown. Please try again."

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
        # Where a passage sits names speakers, sheets and links.
        "locator",
        "read_notes",
        "read_error",
    }
)
# Titles that stand beside the id of their own source.
_TITLE_OF = {
    "source_a_id": "source_a_title",
    "source_b_id": "source_b_title",
    "policy_source_id": "policy_title",
}
KEEP_KEYS = frozenset({"finding", "fact", "claim", "established"})
DATE_KEYS = ("effective_date", "sent_at", "date", "created_at", "observed_at")
_OPS_KEYS = frozenset({
    "ops_evidence_id", "evidence_id", "evidence_span_id", "ops_citations", "ops_evidence",
})


def _has_ops_references(node: Any) -> bool:
    """Detect new evidence even on a legacy image that lacks the ops package."""
    if isinstance(node, dict):
        return bool(_OPS_KEYS.intersection(node)) or any(
            _has_ops_references(value) for value in node.values()
        )
    return isinstance(node, list) and any(_has_ops_references(value) for value in node)


def _walk(node: Any, sources: set[str], chunks: set[str]) -> None:
    if isinstance(node, dict):
        for k in ("source_id", "supersedes_source_id", *_TITLE_OF):
            if isinstance(node.get(k), str):
                sources.add(node[k])
        if isinstance(node.get("chunk_id"), str):
            chunks.add(node["chunk_id"])
        # As in ``_system``: an ``id`` beside a ``source_id`` is something else's.
        if isinstance(node.get("id"), str) and "source_id" not in node:
            sources.add(node["id"])
            if "text" in node or "locator" in node:
                # A source page lists its passages by their own id.
                chunks.add(node["id"])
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
    "(s.origin IN ('email', 'teams_chat', 'teams_meeting') OR (s.origin = 'clickup' AND ("
    "(s.provider_item_type IS NULL AND NOT "
    + _IN_OPEN_SPACE.format(task="s.external_ref")
    + ") OR EXISTS (SELECT 1 FROM cmap.source_parent_link l "
    "WHERE l.source_id = s.id AND l.origin = 'clickup' AND l.retracted_at IS NULL "
    "AND l.locator->>'task_id' IS NOT NULL AND NOT "
    + _IN_OPEN_SPACE.format(task="(l.locator->>'task_id')")
    + "))))"
)
_PLACEHOLDER = {
    "email": "Email",
    "clickup": "ClickUp task",
    "teams_chat": "Teams file or chat",
    "teams_meeting": "Teams meeting",
}
_ID_BATCH = 500
_KNOWN = (
    "WITH known AS (SELECT cursor->'clickup_spaces' AS spaces "
    "FROM cmap.connector_state WHERE origin = 'clickup') "
)
_RIGHTS_AND_SPACES_SQL = (
    "SELECT r.version, c.cursor->'clickup_spaces' "
    "FROM cmap.rights_version r "
    "LEFT JOIN cmap.connector_state c ON c.origin = 'clickup' "
    "WHERE r.id = 1"
)
_SOURCE_CHECK_SQL = (
    f"{_KNOWN}SELECT s.id::text, s.origin, COALESCE({_WITHHELD}, false) "
    "FROM cmap.source s WHERE s.id = ANY(%s::uuid[])"
)
_CHUNK_CHECK_SQL = (
    f"{_KNOWN}SELECT c.source_id::text, c.id::text, s.origin "
    "FROM cmap.chunk c JOIN cmap.source s ON s.id = c.source_id "
    f"WHERE c.id = ANY(%s::uuid[]) AND {_WITHHELD}"
)
_CACHE_MAXSIZE = 100_000


class _WithheldCache:
    """Thread-safe bounded LRU of UUIDs proven absent from ``cmap.source``.

    Existing sources are never negative-cached because paths such as
    ``visibility.upsert_provider_source`` and ClickUp parent links can change a
    source's withholding status without bumping ``rights_version`` or
    ``clickup_spaces``. Any stamp change clears the cache atomically.
    """

    def __init__(self, maxsize: int = _CACHE_MAXSIZE) -> None:
        self._maxsize = maxsize
        self._lock = threading.Lock()
        self._stamp: tuple[int, str] | None = None
        self._absent: OrderedDict[str, None] = OrderedDict()

    def clear(self) -> None:
        with self._lock:
            self._stamp = None
            self._absent.clear()

    def partition(self, stamp: tuple[int, str], ids: list[str]) -> list[str]:
        """Return ``ids`` not yet proven absent at ``stamp``; clear on drift."""
        with self._lock:
            if self._stamp != stamp:
                self._stamp = stamp
                self._absent.clear()
                return list(ids)
            misses: list[str] = []
            for uid in ids:
                if uid in self._absent:
                    self._absent.move_to_end(uid)
                else:
                    misses.append(uid)
            return misses

    def record_absent(self, stamp: tuple[int, str], ids: Iterable[str]) -> None:
        """Remember ``ids`` proven absent from ``cmap.source`` at ``stamp``."""
        with self._lock:
            if self._stamp != stamp:
                return
            for uid in ids:
                if uid in self._absent:
                    self._absent.move_to_end(uid)
                else:
                    self._absent[uid] = None
                    if len(self._absent) > self._maxsize:
                        self._absent.popitem(last=False)

    def __len__(self) -> int:
        with self._lock:
            return len(self._absent)


_withheld_cache = _WithheldCache()


def clear_withheld_cache() -> None:
    """Drop cached non-source UUID lookups (for test isolation)."""
    _withheld_cache.clear()


def _rights_and_spaces_stamp(conn: Any) -> tuple[int, str]:
    row = conn.execute(_RIGHTS_AND_SPACES_SQL, ()).fetchone()
    if row is None:
        raise RuntimeError("rights version missing")
    spaces_key = json.dumps(row[1], sort_keys=True, separators=(",", ":"))
    return int(row[0]), spaces_key


# For a query on ``cmap.source s`` that matches titles: a hidden title must not
# be found by guessing it either.
TITLE_SHOWN_SQL = f"NOT EXISTS ({_KNOWN}SELECT 1 WHERE {_WITHHELD})"


def shown_titles(conn: Any, titles: dict[str, str]) -> dict[str, str]:
    """``{source id: title}`` with every withheld title replaced by its system."""
    hidden, _ = withheld_ids(conn, set(titles), set())
    return {
        sid: _PLACEHOLDER[hidden[sid]] if sid in hidden else title
        for sid, title in titles.items()
    }


def hidden_title_texts(conn: Any, titles: set[str], employee_id: str) -> set[str]:
    """Those of ``titles`` that only withheld sources carry (no ids at hand)."""
    if not titles:
        return set()
    from brain.visibility import source_visible_sql

    visible, params = source_visible_sql("s", employee_id)
    rows = conn.execute(
        f"SELECT s.title FROM cmap.source s WHERE s.title = ANY(%s::text[]) "
        f"GROUP BY s.title HAVING bool_or(({visible}) AND {TITLE_SHOWN_SQL}) IS NOT TRUE",
        (sorted(titles), *params),
    ).fetchall()
    return {str(r[0]) for r in rows}


def withheld_ids(
    conn: Any, sources: set[str], chunks: set[str]
) -> tuple[dict[str, str], dict[str, str]]:
    """Source and chunk ids whose raw text nobody may read, with their system."""
    src = [s for s in sources if _is_uuid(s)]
    chk = [c for c in chunks if _is_uuid(c)]
    if not src and not chk:
        return {}, {}
    withheld_src: dict[str, str] = {}
    withheld_chk: dict[str, str] = {}
    # Typed uuid arrays keep both lookups on their primary-key indexes, but only
    # while they are short: from about 2,000 ids the database reads every email,
    # Teams and ClickUp source instead, which took minutes (#2080).
    if src:
        stamp = _rights_and_spaces_stamp(conn)
        src_misses = _withheld_cache.partition(stamp, src)
        for start in range(0, len(src_misses), _ID_BATCH):
            batch = src_misses[start : start + _ID_BATCH]
            seen: set[str] = set()
            for sid, origin, is_withheld in conn.execute(
                _SOURCE_CHECK_SQL, (batch,)
            ).fetchall():
                seen.add(sid)
                if is_withheld:
                    withheld_src[sid] = origin
            # Cache only UUIDs absent from cmap.source so existing sources that
            # change visibility without bumping rights_version are rechecked.
            absent = [uid for uid in batch if str(UUID(uid)) not in seen]
            if absent:
                _withheld_cache.record_absent(stamp, absent)
    for start in range(0, len(chk), _ID_BATCH):
        batch = chk[start : start + _ID_BATCH]
        for sid, cid, origin in conn.execute(_CHUNK_CHECK_SQL, (batch,)).fetchall():
            withheld_src[sid] = origin
            withheld_chk[cid] = origin
    return withheld_src, withheld_chk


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
        _name_systems(out, node, mail_src)
        return {k: _redact(v, mail_src, mail_chunks) for k, v in out.items()}
    out = {k: _redact(v, mail_src, mail_chunks) for k, v in node.items()}
    _name_systems(out, node, mail_src)
    return out


def _name_systems(
    out: dict[str, Any], node: dict[str, Any], mail_src: dict[str, str]
) -> None:
    """The sides of a disagreement and a decision's policy carry only titles."""
    for id_key, title_key in _TITLE_OF.items():
        system = mail_src.get(str(node.get(id_key)))
        if system is not None:
            out[title_key] = _PLACEHOLDER[system]


def _system(
    node: dict[str, Any], mail_src: dict[str, str], mail_chunks: dict[str, str]
) -> str | None:
    """The withheld system this object points at, if any."""
    keys = [(mail_src, "source_id"), (mail_chunks, "chunk_id")]
    if "source_id" not in node:
        keys += [(mail_src, "id"), (mail_chunks, "id")]
    for ids, key in keys:
        value = node.get(key)
        if isinstance(value, str) and value in ids:
            return ids[value]
    return None


def pin_batch_rights() -> None:
    """Retrying one question cannot refresh the other replies in a batch."""
    request = _REQUEST.get()
    if request is not None:
        request["batch"] = True


def again_if_rights_moved[T](produce: Callable[[], T]) -> T:
    """``produce``, and once more if rights moved while it ran.

    The first result could not be published. The second one reads everything
    afresh and is checked against the version read just before it, so the
    check itself is the same one.
    """
    from brain.db import get_pool, question_connections
    from brain.intake.mail_copies import current_rights_version

    started = time.monotonic()
    result = produce()
    request = _REQUEST.get()
    if request is None or request.get("batch"):
        return result
    if time.monotonic() - started > ASK_AGAIN_WITHIN_S:
        return result
    try:
        with question_connections(), get_pool().connection() as conn:
            now = current_rights_version(conn)
    except Exception:  # noqa: BLE001 - the middleware checks and withholds
        return result
    if now == request["built_at"]:
        return result
    logger.warning(
        "rights moved from version %s to %s while the answer was built; asking again",
        request["built_at"],
        now,
    )
    request["built_at"] = now
    return produce()


def redact_mail(
    conn: Any,
    payload: Any,
    *,
    employee_id: UUID | None = None,
    expected_rights_version: int | None = None,
) -> Any:
    if _has_ops_references(payload):
        from ops.privacy import redact_ops_payload

        payload = redact_ops_payload(conn, payload, employee_id, expected_rights_version)
    sources: set[str] = set()
    chunks: set[str] = set()
    _walk(payload, sources, chunks)
    mail_src, mail_chunks = withheld_ids(conn, sources, chunks)
    if not mail_src and not mail_chunks:
        return payload
    payload = _redact(payload, mail_src, mail_chunks)
    names = _file_names(conn, mail_src)
    return _unname(payload, names) if names is not None else payload


def _file_names(conn: Any, hidden: dict[str, str]) -> re.Pattern[str] | None:
    """The withheld files' own names, which an answer's prose may repeat."""
    ids = list(hidden)
    rows: list[Any] = []
    for start in range(0, len(ids), _ID_BATCH):
        rows += conn.execute(
            "SELECT original_filename FROM cmap.source WHERE id = ANY(%s::uuid[]) "
            "AND provider_item_type IS NOT NULL",
            (ids[start : start + _ID_BATCH],),
        ).fetchall()
    # Only a whole name with its ending: a bare word could be ordinary prose.
    names = {r[0] for r in rows if r[0] and re.search(r"[^.]\.\w{1,8}$", r[0])}
    if not names:
        return None
    longest_first = sorted(names, key=len, reverse=True)
    return re.compile(
        r"(?<!\w)(?:" + "|".join(map(re.escape, longest_first)) + r")(?!\w)", re.I
    )


def _unname(node: Any, names: re.Pattern[str]) -> Any:
    """Take the names out of prose; what an open source itself says stays."""
    if isinstance(node, str):
        return names.sub("a file", node)
    if isinstance(node, list):
        return [_unname(v, names) for v in node]
    if not isinstance(node, dict):
        return node
    own = any(k in node for k in ("id", "source_id", "chunk_id"))
    return {
        k: v
        if k.endswith("title") or (own and k in RAW_KEYS)
        else _unname(v, names)
        for k, v in node.items()
    }


async def _buffer_screenable_response(response: Any) -> bytes:
    body = bytearray()
    async with asyncio.timeout(15):
        async for chunk in response.body_iterator:
            if len(body) + len(chunk) > 16 * 1024 * 1024:
                raise ValueError("response exceeds screening limit")
            body.extend(chunk)
    return bytes(body)


def _mcp_text_from_screened(payload: Any) -> None:
    """Keep the MCP text and structured representations under the same rights check."""
    for reply in payload if isinstance(payload, list) else [payload]:
        result = reply.get("result") if isinstance(reply, dict) else None
        if isinstance(result, dict) and "structuredContent" in result:
            result["content"] = [{"type": "text", "text": json.dumps(result["structuredContent"])}]


class MailPrivacyMiddleware(BaseHTTPMiddleware):
    """Screen evidence before releasing response bytes."""

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        from brain.db import page_connections

        # Endpoint threads copy this context, so the whole request is covered.
        with page_connections():
            return await self._screened(request, call_next)

    async def _screened(self, request: Request, call_next: Any) -> Response:
        from brain.db import get_pool, question_connections
        from brain.intake.mail_copies import current_rights_version, result_publishable

        path = getattr(getattr(request, "url", None), "path", "?")

        def unavailable(why: str, *details: Any, say: str = NOT_CHECKED) -> Response:
            # Why, never what: no response body and no error text, which can
            # quote the evidence.
            logger.warning("evidence withheld on %s: " + why, path, *details)
            return Response(
                json.dumps({"detail": say}),
                status_code=503,
                media_type="application/json",
            )

        if request is not None and request.url.path in ("/health", "/logs"):
            # Neither carries evidence (the kept log holds no free text, #2601), and
            # both must work while the database does not.
            return await call_next(request)

        # Questions pass here too, so these short checks use their connections: slow
        # pages holding all of their own must not delay or refuse a question.
        def rights_versions() -> tuple[int, int | None]:
            with question_connections(), get_pool().connection() as conn:
                legacy_version = current_rights_version(conn)
                ops_version: int | None = None
                try:
                    reg = conn.execute("SELECT to_regclass('ops.privacy_state')").fetchone()
                    if reg is not None and reg[0] is not None:
                        from ops.privacy import current_ops_rights_version

                        ops_version = current_ops_rights_version(conn)
                except Exception:  # noqa: BLE001 - responses referring to ops are withheld
                    ops_version = None
                return legacy_version, ops_version

        def screen(payload: Any) -> tuple[Any, int | None]:
            """The redacted payload, and the version that made it unpublishable."""
            employee_id = None
            has_ops = _has_ops_references(payload)
            if has_ops:
                if ops_built_at is None:
                    raise RuntimeError("operational rights were unavailable at request start")
                mcp_service = path == "/mcp" and getattr(request.state, "ops_employee_id", None) is None
                if not mcp_service and request is not None and request.headers.get("x-user-id"):
                    from brain.api.deps import current_user

                    user = current_user(
                        request.headers.get("x-brain-token", ""), request.headers["x-user-id"]
                    )
                    employee_id = UUID(user.employee_id)
            with question_connections(), get_pool().connection() as conn:
                if has_ops:
                    payload = redact_mail(
                        conn, payload, employee_id=employee_id, expected_rights_version=ops_built_at
                    )
                else:
                    payload = redact_mail(conn, payload)
                if result_publishable(conn, rights["built_at"]):
                    return payload, None
                return None, current_rights_version(conn)

        try:
            # Keep rights waits off the AnyIO workers used by the sync health route.
            built_at, ops_built_at = await asyncio.to_thread(rights_versions)
        except Exception as exc:  # noqa: BLE001 - never publish with unknown rights
            return unavailable("rights version unreadable (%s)", type(exc).__name__)
        rights = {"built_at": built_at}
        _REQUEST.set(rights)
        response = await call_next(request)
        media_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        # Only the router's evidence-free documentation is served as HTML.
        if path in ("/docs", "/redoc") and media_type == "text/html":
            return response
        if response.status_code in (204, 304) or getattr(request, "method", "") == "HEAD":
            return Response(status_code=response.status_code, headers=dict(response.headers))
        if media_type and media_type != "application/json" and not media_type.endswith("+json"):
            return unavailable("unsupported evidence response format")
        try:
            body = await _buffer_screenable_response(response)
        except Exception as exc:  # noqa: BLE001 - never publish an unchecked stream
            return unavailable("response could not be screened (%s)", type(exc).__name__)
        if not body and "location" not in response.headers and "content-disposition" not in response.headers:
            return Response(status_code=response.status_code, headers=dict(response.headers))
        if media_type != "application/json" and not media_type.endswith("+json"):
            return unavailable("unsupported evidence response format")
        if "location" in response.headers or "content-disposition" in response.headers:
            return unavailable("unsupported evidence response headers")
        headers = {
            k: v for k, v in response.headers.items() if k.lower() != "content-length"
        }
        try:
            parsed = json.loads(body)
        except ValueError:
            return unavailable("malformed JSON response")
        try:
            payload, moved_to = await asyncio.to_thread(screen, parsed)
            if moved_to is not None:
                return unavailable(
                    "rights moved from version %s to %s while the answer was built",
                    rights["built_at"],
                    moved_to,
                    say=NOT_SHOWN,
                )
            if path == "/mcp":
                _mcp_text_from_screened(payload)
                body = json.dumps(payload).encode("utf-8")
            elif payload is not parsed:
                body = json.dumps(payload).encode("utf-8")
        except Exception as exc:  # noqa: BLE001 - never leak raw mail on a failed check
            return unavailable("the privacy check failed (%s)", type(exc).__name__)
        return Response(body, status_code=response.status_code, headers=headers)
