"""ClickUp attachment surface discovery, SSRF-safe download, and parent linking (#768 Steps 4-5).

Discovers attachments across all 5 ClickUp surfaces:
1. Task details & description URLs (``GET /task/{id}``)
2. Task comments (``GET /task/{id}/comment``)
3. Comment replies (``GET /comment/{id}/reply``)
4. ClickUp Doc pages (passed from ``clickup_docs``)
5. File-valued task custom fields

Enforces fail-closed HTTPS + ClickUp CDN host allowlist + public-IP DNS
validation on the initial URL and every redirect hop, strips ClickUp API
``Authorization`` headers on attachment downloads, supports one signed-URL
refresh retry on 401/403/410, enforces streaming byte caps (200 MB default),
and preserves permanent multi-parent links in ``cmap.source_parent_link`` even
when identical bytes are deduplicated across tasks or surfaces.
"""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import posixpath
import re
import socket
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx
from psycopg.types.json import Jsonb

from brain import storage as storage_mod
from brain.config import get_settings
from brain.db import MAIN_LANE, insert_job
from brain.graph_ms import get_retry
from brain.intake.clickup_inventory import (
    _extract_urls_from_text,
    extract_comment_attachments,
)
from brain.intake.retract import (
    preclear_descriptions,
    quarantine_or_revoke_source,
    retract_or_delete_source_data,
)
from brain.intake.sizing import CLICKUP, comment_replies, task_comments
from brain.read.attachment_relevance import (
    CLICKUP_IMAGE_DISABLED_REASON,
    EXTRACTED_PDF_SUFFIX,
    queue_unread,
    reconsider_design_skip,
)
from brain.read.detect import KIND_IMAGE, DetectError, detect_kind
from brain.read.pdfium_lock import pdfium_lock
from brain.visibility import (
    leave_shared_source,
    normalize_visibility,
    refresh_linked_visibility,
    restrict_skipped_provider,
    shared_source,
    upsert_provider_source,
)

logger = logging.getLogger(__name__)

MAX_ATTACHMENT_BYTES = 200 * 1024 * 1024
# Supabase Storage's global upload limit. Larger files are never sent: the
# server drops the connection mid-upload instead of answering HTTP 413.
MAX_RAW_STORAGE_BYTES = 50 * 1024 * 1024
MAX_PDF_EXTRACT_PAGES = 200
MAX_REDIRECTS = 3
DEFAULT_ALLOWED_HOSTS: tuple[str, ...] = (
    "clickup-attachments.com",
    "*.clickup-attachments.com",
    "attachments.clickup.com",
    "attachments-public.clickup.com",
    "files.clickup.com",
)


class UnsafeDownloadError(ValueError):
    """Raised when an attachment URL violates scheme, allowlist, SSRF, or size limits."""


class AttachmentAccessError(RuntimeError):
    """Raised when an attachment CDN URL returns 401/403/404/410 after refresh."""

    def __init__(self, status_code: int, message: str = "") -> None:
        self.status_code = status_code
        super().__init__(message or f"attachment access HTTP {status_code}")


@dataclass
class AttachmentCandidate:
    workspace_id: str
    provider_id: str
    surface: str
    parent_type: str
    parent_id: str
    task_id: str | None
    filename: str
    url: str
    mimetype: str | None = None
    size_bytes: int | None = None
    visibility_scope: str = "quarantined"
    allowed_employee_ids: list[str] = field(default_factory=list)
    quarantine_reason: str | None = None
    locator: dict[str, Any] = field(default_factory=dict)


def _is_allowed_attachment_url(url: str) -> bool:
    """True only when an inline text/segment link targets an allowlisted HTTPS CDN host."""
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return False
    return (
        parsed.scheme.lower() == "https"
        and bool(parsed.hostname)
        and _host_matches_allowlist(parsed.hostname, DEFAULT_ALLOWED_HOSTS)
    )


def _host_matches_allowlist(hostname: str, patterns: tuple[str, ...]) -> bool:
    host = hostname.lower().rstrip(".")
    for pat in patterns:
        p = pat.lower().rstrip(".")
        if p.startswith("*."):
            suffix = p[2:]
            if host == suffix or host.endswith(f".{suffix}"):
                return True
        elif host == p:
            return True
    return False


def _ip_is_public(ip_text: str) -> bool:
    addr = ipaddress.ip_address(ip_text.split("%", 1)[0])
    return not (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_reserved
        or addr.is_unspecified
    )


def default_public_dns_resolver(hostname: str, port: int) -> list[str]:
    """Resolve ``hostname`` via system DNS and return all resolved IP strings."""
    try:
        infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise UnsafeDownloadError(
            f"DNS lookup failed for attachment host {hostname!r}"
        ) from exc
    ips = [str(info[4][0]) for info in infos if info[4]]
    if not ips:
        raise UnsafeDownloadError(f"DNS returned no addresses for {hostname!r}")
    return ips


def validate_attachment_url(
    url: str,
    *,
    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_HOSTS,
    resolver: Callable[[str, int], list[str]] | None = None,
) -> str:
    """Validate HTTPS scheme, host allowlist, and non-private resolved IPs."""
    if not url or not isinstance(url, str):
        raise UnsafeDownloadError("empty attachment URL")
    parsed = urlparse(url.strip())
    if parsed.scheme.lower() != "https":
        raise UnsafeDownloadError(
            f"non-HTTPS attachment URL rejected: {parsed.scheme!r}"
        )
    if parsed.username or parsed.password or not parsed.hostname:
        raise UnsafeDownloadError("attachment URL missing host or contains userinfo")
    hostname = parsed.hostname.lower()
    port = parsed.port or 443

    # Block literal IP addresses unless public and explicitly allowlisted.
    try:
        ipaddress.ip_address(hostname.split("%", 1)[0])
        is_ip_literal = True
    except ValueError:
        is_ip_literal = False

    if is_ip_literal and not _ip_is_public(hostname):
        raise UnsafeDownloadError(f"private/loopback IP URL rejected: {hostname!r}")
    if not _host_matches_allowlist(hostname, allowed_hosts):
        raise UnsafeDownloadError(f"attachment host not in allowlist: {hostname!r}")

    resolve_fn = resolver or default_public_dns_resolver
    if not is_ip_literal:
        resolved_ips = resolve_fn(hostname, port)
        if not resolved_ips:
            raise UnsafeDownloadError(f"attachment host resolved no IPs: {hostname!r}")
        for ip_str in resolved_ips:
            try:
                is_pub = _ip_is_public(ip_str)
            except ValueError as exc:
                raise UnsafeDownloadError(
                    f"invalid resolved IP address {ip_str!r}"
                ) from exc
            if not is_pub:
                raise UnsafeDownloadError(
                    f"attachment host resolved to non-public IP {ip_str!r}"
                )
    return url.strip()


def _build_sanitized_request(client: httpx.Client, url: str, method: str) -> httpx.Request:
    req = client.build_request(method, url)
    for key in list(req.headers.keys()):
        if key.lower() == "authorization":
            del req.headers[key]
    return req


def safe_download_attachment(
    client: httpx.Client,
    url: str,
    *,
    refresh_url: Callable[[str], str | None] | None = None,
    max_bytes: int = MAX_ATTACHMENT_BYTES,
    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_HOSTS,
    max_redirects: int = MAX_REDIRECTS,
    check_only: bool = False,
    resolver: Callable[[str, int], list[str]] | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """Safely download attachment bytes without leaking API credentials or SSRF."""
    current_url = validate_attachment_url(
        url, allowed_hosts=allowed_hosts, resolver=resolver
    )
    refreshed = False
    method = "HEAD" if check_only else "GET"

    while True:
        redirects = 0
        hop_url = current_url
        while True:
            req = _build_sanitized_request(client, hop_url, method)
            # Never let the client follow a redirect before it is checked here.
            resp = client.send(req, stream=True, follow_redirects=False)
            try:
                if resp.status_code in (301, 302, 303, 307, 308):
                    location = resp.headers.get("location")
                    if not location:
                        raise UnsafeDownloadError(
                            "redirect response missing Location header"
                        )
                    redirects += 1
                    if redirects > max_redirects:
                        raise UnsafeDownloadError(
                            f"attachment exceeded max redirects ({max_redirects})"
                        )
                    next_url = urljoin(hop_url, location)
                    hop_url = validate_attachment_url(
                        next_url, allowed_hosts=allowed_hosts, resolver=resolver
                    )
                    continue

                # Signed URLs can be valid for GET only. Check the response
                # headers in that case and close without reading the body.
                if method == "HEAD" and resp.status_code in (401, 403, 405, 501):
                    method = "GET"
                    continue
                if resp.status_code in (401, 403, 410):
                    if not refreshed and refresh_url is not None:
                        refreshed = True
                        new_url = refresh_url(hop_url)
                        if new_url:
                            current_url = validate_attachment_url(
                                new_url,
                                allowed_hosts=allowed_hosts,
                                resolver=resolver,
                            )
                            break
                    raise AttachmentAccessError(
                        resp.status_code,
                        f"attachment request returned HTTP {resp.status_code}",
                    )

                if resp.status_code == 404:
                    raise AttachmentAccessError(404, "attachment not found (HTTP 404)")
                resp.raise_for_status()

                if check_only:
                    return b"", {}

                declared_len = resp.headers.get("content-length")
                if (declared_len or "").isdigit() and int(declared_len) > max_bytes:
                    raise UnsafeDownloadError(
                        f"attachment Content-Length {declared_len} exceeds max_bytes ({max_bytes})"
                    )

                buf = bytearray()
                for chunk in resp.iter_bytes(chunk_size=65536):
                    if len(buf) + len(chunk) > max_bytes:
                        raise UnsafeDownloadError(
                            f"attachment stream exceeds max_bytes ({max_bytes})"
                        )
                    buf.extend(chunk)
                return bytes(buf), {
                    "final_url": hop_url,
                    "redirects": redirects,
                    "refreshed": refreshed,
                    "content_type": resp.headers.get("content-type"),
                }
            finally:
                resp.close()
        # Loop continues with refreshed current_url.


def _pick_url_and_name(
    raw: dict[str, Any] | None = None,
    fallback_url: str | None = None,
    fallback_name: str | None = None,
) -> tuple[str | None, str]:
    raw_d = raw or {}
    url = (
        fallback_url
        or raw_d.get("url")
        or raw_d.get("url_w_query")
        or raw_d.get("url_w_host")
        or raw_d.get("thumbnail_large")
    )
    name = (
        fallback_name
        or raw_d.get("title")
        or raw_d.get("name")
        or raw_d.get("file_name")
        or raw_d.get("filename")
    )
    if not name and url:
        name = posixpath.basename(urlparse(str(url)).path) or "attachment"
    return (str(url) if url else None), str(name or "attachment")


def _provider_key(att_id: str | None, url: str) -> str:
    if att_id:
        return str(att_id)
    parsed = urlparse(url)
    base = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
    return "url:" + hashlib.sha256(base.encode()).hexdigest()[:24]


def _make_candidate(
    *,
    workspace_id: str,
    surface: str,
    parent_type: str,
    parent_id: str,
    task_id: str | None,
    raw: dict[str, Any] | None = None,
    url: str | None = None,
    filename: str | None = None,
    visibility_scope: str = "quarantined",
    allowed_employee_ids: list[str] | None = None,
    quarantine_reason: str | None = None,
) -> AttachmentCandidate | None:
    resolved_url, resolved_name = _pick_url_and_name(raw, url, filename)
    if not resolved_url:
        return None
    raw_d = raw or {}
    att_id = str(raw_d["id"]) if raw_d.get("id") is not None else None
    mime = raw_d.get("mimetype") or raw_d.get("mime_type")
    if not mime and isinstance(raw_d.get("type"), str) and "/" in raw_d["type"]:
        mime = raw_d["type"]
    size = raw_d.get("size")
    try:
        size_int = int(size) if size is not None else None
    except (TypeError, ValueError):
        size_int = None
    return AttachmentCandidate(
        workspace_id=workspace_id,
        provider_id=_provider_key(att_id, resolved_url),
        surface=surface,
        parent_type=parent_type,
        parent_id=parent_id,
        task_id=task_id,
        filename=resolved_name,
        url=resolved_url,
        mimetype=str(mime) if mime else None,
        size_bytes=size_int,
        visibility_scope=visibility_scope,
        allowed_employee_ids=list(allowed_employee_ids or []),
        quarantine_reason=quarantine_reason,
        locator={
            "surface": surface,
            "parent_type": parent_type,
            "parent_id": parent_id,
            "task_id": task_id,
            "attachment_id": att_id,
            # ClickUp gives a changed file a new id or version, and a new address.
            "file_version": str(raw_d.get("version") or 0),
        },
    )


def _comment_raw_attachments(
    client: httpx.Client,
    workspace_id: str,
    comment: dict[str, Any],
    *,
    task_id: str,
    surface: str,
    vis: str,
    allowed: list[str],
    qreason: str | None,
) -> list[AttachmentCandidate]:
    cid = str(comment.get("id") or "")
    out: list[AttachmentCandidate] = []
    seen: set[str] = set()

    def _add(cand: AttachmentCandidate | None) -> None:
        if cand is None or cand.provider_id in seen:
            return
        seen.add(cand.provider_id)
        out.append(cand)

    for att in comment.get("attachments") or []:
        if isinstance(att, dict):
            _add(
                _make_candidate(
                    workspace_id=workspace_id,
                    surface=surface,
                    parent_type=surface,
                    parent_id=cid,
                    task_id=task_id,
                    raw=att,
                    visibility_scope=vis,
                    allowed_employee_ids=allowed,
                    quarantine_reason=qreason,
                )
            )
    segments = comment.get("comment")
    if isinstance(segments, list):
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            attrs = (
                seg.get("attributes") if isinstance(seg.get("attributes"), dict) else {}
            )
            if isinstance(seg.get("attachment"), dict):
                _add(
                    _make_candidate(
                        workspace_id=workspace_id,
                        surface=surface,
                        parent_type=surface,
                        parent_id=cid,
                        task_id=task_id,
                        raw=seg["attachment"],
                        visibility_scope=vis,
                        allowed_employee_ids=allowed,
                        quarantine_reason=qreason,
                    )
                )
            elif str(seg.get("type") or "").lower() in {
                "attachment",
                "image",
                "file",
                "frame",
            }:
                payload = seg.get(str(seg.get("type")).lower())
                _add(
                    _make_candidate(
                        workspace_id=workspace_id,
                        surface=surface,
                        parent_type=surface,
                        parent_id=cid,
                        task_id=task_id,
                        raw=payload if isinstance(payload, dict) else seg,
                        url=attrs.get("url") or seg.get("url"),
                        filename=attrs.get("title") or attrs.get("name"),
                        visibility_scope=vis,
                        allowed_employee_ids=allowed,
                        quarantine_reason=qreason,
                    )
                )
            elif isinstance(attrs, dict) and attrs.get("link"):
                link = str(attrs["link"])
                if _is_allowed_attachment_url(link):
                    _add(
                        _make_candidate(
                            workspace_id=workspace_id,
                            surface=surface,
                            parent_type=surface,
                            parent_id=cid,
                            task_id=task_id,
                            url=link,
                            filename=seg.get("text")
                            if isinstance(seg.get("text"), str)
                            else None,
                            visibility_scope=vis,
                            allowed_employee_ids=allowed,
                            quarantine_reason=qreason,
                        )
                    )
    # Fallback text URLs preserving inventory semantics when raw URLs appear in comment_text.
    desc = extract_comment_attachments(comment, task_id=task_id, surface=surface)
    if desc:
        linked = {urlparse(c.url).path for c in out}
        for url in _extract_urls_from_text(str(comment.get("comment_text") or "")):
            if _is_allowed_attachment_url(url) and urlparse(url).path not in linked:
                _add(
                    _make_candidate(
                        workspace_id=workspace_id,
                        surface=surface,
                        parent_type=surface,
                        parent_id=cid,
                        task_id=task_id,
                        url=url,
                        visibility_scope=vis,
                        allowed_employee_ids=allowed,
                        quarantine_reason=qreason,
                    )
                )
    return out


def discover_task_attachments(  # noqa: C901 - over the limit before the check existed
    client: httpx.Client,
    workspace_id: str,
    task: dict[str, Any],
    *,
    acl: Any | None = None,
    include_comments: bool = True,
    include_replies: bool = True,
    fetch_task_detail: bool = False,
    scan: dict[str, Any] | None = None,
) -> list[AttachmentCandidate]:
    """Discover all attachment candidates on one task across task, comment, reply & custom fields.

    ``scan`` receives what the caller needs before it may drop old links:
    ``denied`` (the HTTP status when ClickUp refused the task) and ``complete``
    (every surface was read, so a file not returned is no longer attached).
    """
    scan = scan if scan is not None else {}
    scan.update(
        denied=None,
        complete=fetch_task_detail and include_comments and include_replies,
    )
    tid = str(task.get("id") or "")
    task_obj = task
    if fetch_task_detail and tid:
        try:
            task_obj = get_retry(
                client,
                f"{CLICKUP}/task/{tid}",
                params={"include_subtasks": "true"},
            ).json()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (403, 404):
                raise
            scan.update(denied=exc.response.status_code, complete=False)
            return []
        team_id = task_obj.get("team_id")
        if team_id is not None and str(team_id) != str(workspace_id):
            # A token may open several workspaces; never file one under another.
            scan["complete"] = False
            return []

    if acl is not None:
        vis, allowed, qreason = acl.resolve_task_visibility(task_obj)
    else:
        vis, allowed, qreason = "quarantined", [], "missing_workspace_acl"

    out: list[AttachmentCandidate] = []
    seen_surface_keys: set[tuple[str, str, str]] = set()

    def _add(cand: AttachmentCandidate | None) -> None:
        if cand is None:
            return
        k = (cand.surface, cand.parent_id, cand.provider_id)
        if k not in seen_surface_keys:
            seen_surface_keys.add(k)
            out.append(cand)

    # 1. Task detail attachments + description links.
    for att in task_obj.get("attachments") or []:
        if isinstance(att, dict):
            _add(
                _make_candidate(
                    workspace_id=workspace_id,
                    surface="task_attachment",
                    parent_type="task",
                    parent_id=tid,
                    task_id=tid,
                    raw=att,
                    visibility_scope=vis,
                    allowed_employee_ids=allowed,
                    quarantine_reason=qreason,
                )
            )
    for url in _extract_urls_from_text(
        str(task_obj.get("description") or task_obj.get("text_content") or "")
    ):
        if _is_allowed_attachment_url(url):
            _add(
                _make_candidate(
                    workspace_id=workspace_id,
                    surface="task_description",
                    parent_type="task",
                    parent_id=tid,
                    task_id=tid,
                    url=url,
                    visibility_scope=vis,
                    allowed_employee_ids=allowed,
                    quarantine_reason=qreason,
                )
            )

    # 2. File-valued custom fields.
    for cf in task_obj.get("custom_fields") or []:
        if not isinstance(cf, dict):
            continue
        ctype = str(cf.get("type") or "").lower()
        val = cf.get("value")
        is_file_cf = ctype in {"attachment", "attachments", "file", "files"} or (
            isinstance(val, list)
            and any(
                isinstance(v, dict)
                and (v.get("url") or v.get("mimetype") or v.get("extension"))
                for v in val
            )
        )
        if not is_file_cf:
            continue
        items = (
            val if isinstance(val, list) else ([val] if isinstance(val, dict) else [])
        )
        cf_pid = f"{tid}:{cf.get('id')}"
        for item in items:
            if isinstance(item, dict):
                _add(
                    _make_candidate(
                        workspace_id=workspace_id,
                        surface="custom_field",
                        parent_type="task_custom_field",
                        parent_id=cf_pid,
                        task_id=tid,
                        raw=item,
                        visibility_scope=vis,
                        allowed_employee_ids=allowed,
                        quarantine_reason=qreason,
                    )
                )

    # 3. Comments & comment replies.
    if include_comments and tid:
        try:
            comments = task_comments(client, tid)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (403, 404):
                raise
            scan["complete"] = False
            comments = []
        for comment in comments:
            if not isinstance(comment, dict):
                continue
            for cand in _comment_raw_attachments(
                client,
                workspace_id,
                comment,
                task_id=tid,
                surface="comment",
                vis=vis,
                allowed=allowed,
                qreason=qreason,
            ):
                _add(cand)
            if include_replies and comment.get("id") is not None:
                cid = str(comment["id"])
                try:
                    replies = comment_replies(client, cid)
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code not in (403, 404):
                        raise
                    scan["complete"] = False
                    replies = []
                for reply in replies:
                    if not isinstance(reply, dict):
                        continue
                    for cand in _comment_raw_attachments(
                        client,
                        workspace_id,
                        reply,
                        task_id=tid,
                        surface="comment_reply",
                        vis=vis,
                        allowed=allowed,
                        qreason=qreason,
                    ):
                        _add(cand)
    return out


def refresh_attachment_url(
    client: httpx.Client, cand: AttachmentCandidate
) -> str | None:
    """Ask ClickUp for a fresh download URL of one task attachment by its id."""
    if not cand.task_id or cand.surface != "task_attachment":
        return None
    try:
        task = get_retry(client, f"{CLICKUP}/task/{cand.task_id}").json()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in (403, 404):
            raise
        return None
    for att in task.get("attachments") or []:
        if isinstance(att, dict) and str(att.get("id")) == cand.provider_id:
            return _pick_url_and_name(att)[0]
    return None


def workspace_readable(client: httpx.Client, workspace_id: str) -> bool:
    """Whether this sign-in still reads the workspace when one task is refused.

    An expired sign-in, a rate limit or an outage raises, so a refusal is only
    ever blamed on the task while everything else still answers.
    """
    try:
        body = get_retry(client, f"{CLICKUP}/team/{workspace_id}/space").json()
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in (403, 404):
            raise
        return False
    return bool(body.get("spaces"))


def reconcile_file_links(
    conn: Any,
    workspace_id: str,
    *,
    seen: set[tuple[str, str, str]],
    task_id: str | None = None,
    doc_id: str | None = None,
    denied_reason: str | None = None,
    preclear_only: bool = False,
) -> int:
    """Drop the file links of one scanned task or Doc that are gone from it.

    ``seen`` holds ``(surface, parent_id, provider_id)`` of an authoritative
    scan. With ``denied_reason`` the parent itself was refused, so all its links
    go and a file nothing else carries is quarantined instead of retracted.
    A file something else usable carries stays: another ClickUp parent, under
    that parent's permission, a live message or an upload by hand.

    With preclear_only, prepare large files before page withdrawals take locks.
    The normal pass checks the links again before changing them.
    """
    from brain.intake.message_files import has_usable_carrier  # noqa: PLC0415
    from ops import intake_bridge

    if task_id is not None:
        parent_sql, param = "l.locator->>'task_id' = %s", task_id
    else:
        parent_sql, param = (
            "l.parent_type = 'doc_page' AND starts_with(l.parent_id, %s)",
            f"{doc_id}:",
        )
    rows = conn.execute(
        "SELECT l.id, l.source_id::text, l.surface, l.parent_id, "
        "COALESCE(l.locator->>'provider_id', l.locator->>'attachment_id') "
        "FROM cmap.source_parent_link l JOIN cmap.source s ON s.id = l.source_id "
        "WHERE l.origin = 'clickup' AND l.workspace_id = %s AND l.retracted_at IS NULL "
        f"AND s.provider_item_type IS DISTINCT FROM 'doc_page' AND {parent_sql}",
        (workspace_id, param),
    ).fetchall()
    # A link stored before provider ids were kept proves nothing by absence.
    rows = [
        row
        for row in rows
        if denied_reason is not None
        or (row[4] is not None and (row[2], row[3], row[4]) not in seen)
    ]
    # Every file about to lose its last link, before the first one takes a lock.
    gone = [row[0] for row in rows]
    preclear_descriptions(
        conn,
        [
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT l.source_id::text FROM cmap.source_parent_link l "
                "WHERE l.id = ANY(%(gone)s) AND NOT EXISTS ("
                "SELECT 1 FROM cmap.source_parent_link o WHERE o.source_id = l.source_id "
                "AND o.retracted_at IS NULL AND o.id <> ALL(%(gone)s))",
                {"gone": gone},
            ).fetchall()
        ],
    )
    if preclear_only:
        return 0
    dropped = 0
    withdrawn = set()
    for link_id, source_id, _surface, _parent_id, provider_id in rows:
        conn.execute(
            "UPDATE cmap.source_parent_link SET retracted_at = now() WHERE id = %s",
            (link_id,),
        )
        dropped += 1
        if has_usable_carrier(conn, source_id):
            if provider_id not in {p for _, _, p in seen}:
                # It no longer counts as another holder of these bytes.
                conn.execute(
                    "UPDATE cmap.clickup_content_item SET source_id = NULL, "
                    "status = 'retracted', updated_at = now() WHERE workspace_id = %s "
                    "AND item_type = 'attachment' AND provider_id = %s "
                    "AND source_id = %s::uuid AND NOT EXISTS ("
                    "SELECT 1 FROM cmap.source_parent_link l "
                    "WHERE l.source_id = %s::uuid AND l.retracted_at IS NULL "
                    "AND l.origin = 'clickup' AND l.locator->>'provider_id' = %s)",
                    (workspace_id, provider_id, source_id, source_id, provider_id),
                )
            refresh_linked_visibility(conn, source_id)
        elif denied_reason is not None:
            quarantine_or_revoke_source(conn, source_id, denied_reason)
            withdrawn.add(source_id)
        else:
            retract_or_delete_source_data(conn, [source_id])
            withdrawn.add(source_id)
    if withdrawn and intake_bridge.available(conn):
        for source_id in sorted(withdrawn):
            intake_bridge.withdraw_source(conn, source_id)
    return dropped


def candidates_from_doc_media(
    workspace_id: str, media_links: list[dict[str, Any]]
) -> list[AttachmentCandidate]:
    """Convert ``clickup_docs`` referenced media descriptors into attachment candidates."""
    out: list[AttachmentCandidate] = []
    for item in media_links:
        url = str(item.get("url") or "")
        if not url:
            continue
        parent_id = str(item.get("parent_id") or "")
        name = (
            item.get("filename")
            or posixpath.basename(urlparse(url).path)
            or "doc_media"
        )
        out.append(
            AttachmentCandidate(
                workspace_id=workspace_id,
                provider_id=_provider_key(item.get("attachment_id"), url),
                surface="doc_page",
                parent_type="doc_page" if parent_id else "unknown",
                parent_id=parent_id or _provider_key(None, url),
                task_id=None,
                filename=str(name),
                url=url,
                mimetype=item.get("mimetype"),
                size_bytes=item.get("size_bytes"),
                visibility_scope=str(item.get("visibility_scope") or "quarantined"),
                allowed_employee_ids=list(item.get("allowed_employee_ids") or []),
                quarantine_reason=item.get("quarantine_reason"),
                locator={"surface": "doc_page", "parent_id": parent_id},
            )
        )
    return out


def _record_content_item(
    conn: Any,
    cand: AttachmentCandidate,
    *,
    parent_type: str,
    parent_id: str,
    sha256: str | None,
    vis: str,
    allowed: list[str],
    qreason: str | None,
    status: str,
    status_reason: str | None = None,
    source_id: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO cmap.clickup_content_item "
        "(workspace_id, item_type, provider_id, parent_type, parent_id, "
        "content_sha256, visibility_scope, allowed_employee_ids, quarantine_reason, "
        "status, status_reason, source_id, locator_meta) "
        "VALUES (%s, 'attachment', %s, %s, %s, %s, %s, %s::uuid[], %s, %s, %s, %s::uuid, %s) "
        "ON CONFLICT (workspace_id, item_type, provider_id) DO UPDATE SET "
        "parent_type = EXCLUDED.parent_type, parent_id = EXCLUDED.parent_id, "
        "content_sha256 = COALESCE(EXCLUDED.content_sha256, cmap.clickup_content_item.content_sha256), "
        "visibility_scope = EXCLUDED.visibility_scope, "
        "allowed_employee_ids = EXCLUDED.allowed_employee_ids, "
        "quarantine_reason = EXCLUDED.quarantine_reason, status = EXCLUDED.status, "
        "status_reason = EXCLUDED.status_reason, "
        "source_id = COALESCE(EXCLUDED.source_id, cmap.clickup_content_item.source_id), "
        "locator_meta = EXCLUDED.locator_meta, last_seen_at = now(), updated_at = now() "
        # A skip that proves nothing about the bytes keeps the ready row; one
        # that downloaded different bytes must show they could not be stored.
        "WHERE NOT (cmap.clickup_content_item.status = 'ready' "
        "AND cmap.clickup_content_item.source_id IS NOT NULL "
        "AND EXCLUDED.status = 'skipped' "
        "AND (EXCLUDED.content_sha256 IS NULL "
        "OR EXCLUDED.content_sha256 = cmap.clickup_content_item.content_sha256))",
        (
            cand.workspace_id,
            cand.provider_id,
            parent_type,
            parent_id,
            sha256,
            vis,
            allowed,
            qreason,
            status,
            status_reason,
            source_id,
            Jsonb(cand.locator),
        ),
    )
    from ops import intake_bridge

    if intake_bridge.available(conn):
        if status == "ready":
            disposition = "collected"
        elif status == "quarantined":
            disposition = "denied"
        elif (status_reason or "").startswith("unsupported_kind"):
            disposition = "unsupported"
        else:
            disposition = "failed"
        revision = source_id or cand.locator.get("file_version") or sha256 or "unknown"
        intake_bridge.receipt(
            conn, "clickup_attachment", f"{cand.workspace_id}:{cand.provider_id}:{revision}",
            disposition, details={"source_id": source_id},
        )


def _safe_storage_name(filename: str) -> str:
    """Return an ASCII-safe single path segment for Supabase Storage keys."""
    raw = posixpath.basename((filename or "").replace("\\", "/"))
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", raw).strip("._")
    return (cleaned or "attachment")[:120]


def _extract_oversized_pdf_markdown(
    filename: str, raw_bytes: bytes
) -> tuple[bytes | None, int, int] | None:
    """Extract per-page native text as Markdown when a PDF exceeds Storage's upload limit.

    Returns ``(markdown or None, pages inspected, total pages)``; ``None`` when
    the PDF cannot be opened. ``read.pipeline`` reads the page headings back.
    """
    import pypdfium2 as pdfium  # noqa: PLC0415

    with pdfium_lock:
        doc = None
        try:
            doc = pdfium.PdfDocument(raw_bytes)
            total_pages = len(doc)
            inspected = min(total_pages, MAX_PDF_EXTRACT_PAGES)
            sections: list[str] = []
            for idx in range(inspected):
                page = doc[idx]
                try:
                    tp = page.get_textpage()
                    try:
                        text = tp.get_text_bounded().strip()
                    finally:
                        tp.close()
                finally:
                    page.close()
                if text:
                    sections.append(f"## Page {idx + 1}\n{text}")
            if not sections:
                return None, inspected, total_pages
            head = f"# {filename}\n\nPages inspected: {inspected} of {total_pages}\n\n"
            md = head + "\n\n".join(sections) + "\n"
            return md.encode("utf-8"), inspected, total_pages
        except Exception:  # noqa: BLE001 - corrupt/unsupported oversized PDF skips cleanly
            return None
        finally:
            if doc is not None:
                doc.close()


# Skips decided by the bytes themselves: the same version gives the same answer.
_SETTLED_SKIPS = {
    "unsupported_kind": "skipped_unsupported",
    "storage_size_limit_exceeded": "skipped_oversized",
    "oversized_pdf_no_": "skipped_oversized",
}


def _handled_before(
    conn: Any,
    cand: AttachmentCandidate,
    parent: tuple[str, str],
    acl: dict[str, Any],
) -> tuple[Any, ...] | None:
    """The stored row of this exact file version; None when it must be downloaded (#2555).

    A stored file counts only while its source is live and this parent already
    carries it with the same permission; any difference takes the full path.
    """
    version = cand.locator.get("file_version")
    if version is None:
        return None
    row = conn.execute(
        "SELECT i.status, i.status_reason, i.content_sha256, s.id::text, s.kind, "
        "i.quarantine_reason, l.locator->'acl' "
        "FROM cmap.clickup_content_item i "
        "LEFT JOIN cmap.source s ON s.id = i.source_id AND s.retracted_at IS NULL "
        "LEFT JOIN cmap.source_parent_link l ON l.source_id = s.id "
        "AND l.origin = 'clickup' AND l.workspace_id = i.workspace_id "
        "AND l.retracted_at IS NULL "
        "AND (l.parent_type, l.parent_id, l.surface) = (%s, %s, %s) "
        "WHERE i.workspace_id = %s AND i.item_type = 'attachment' "
        "AND i.provider_id = %s AND i.content_sha256 IS NOT NULL "
        "AND i.locator_meta->>'file_version' = %s",
        (*parent, cand.surface, cand.workspace_id, cand.provider_id, version),
    ).fetchone()
    if row is None:
        return None
    status, status_reason, _sha, source_id, _kind, qreason, stored_acl = row
    if status == "skipped":
        settled = (status_reason or "").startswith(tuple(_SETTLED_SKIPS))
        return row if settled else None
    if (
        status in ("ready", "quarantined")
        and source_id
        and stored_acl == acl
        and qreason == acl["reason"]
    ):
        return row
    return None


def ingest_attachment_candidate(
    conn: Any,
    client: httpx.Client,
    cand: AttachmentCandidate,
    *,
    parent_exists: Callable[[str, str], bool] | None = None,
    refresh_url: Callable[[str], str | None] | None = None,
    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_HOSTS,
    max_bytes: int = MAX_ATTACHMENT_BYTES,
    resolver: Callable[[str, int], list[str]] | None = None,
    enqueue_reads: bool = True,
) -> dict[str, Any]:
    """Download, verify, deduplicate, link parent, and store one ClickUp attachment."""
    parent_type = cand.parent_type or "unknown"
    parent_id = cand.parent_id or cand.provider_id
    vis, allowed, qreason = normalize_visibility(
        cand.visibility_scope, cand.allowed_employee_ids, cand.quarantine_reason
    )
    if parent_type == "unknown" or (
        parent_exists is not None and not parent_exists(parent_type, parent_id)
    ):
        parent_type = "unknown"
        vis, allowed, qreason = "quarantined", [], "unknown_parent_acl"

    def _skip(
        outcome: str,
        reason: str,
        sha256: str | None = None,
        placeholder: str | None = None,
    ) -> dict[str, Any]:
        """Record a file we could not store; its stored version keeps today's ACL."""
        restrict_skipped_provider(
            conn,
            workspace_id=cand.workspace_id,
            provider_id=cand.provider_id,
            parent=(parent_type, parent_id, cand.surface),
            visibility=(vis, allowed, qreason),
        )
        _record_content_item(
            conn,
            cand,
            parent_type=parent_type,
            parent_id=parent_id,
            sha256=sha256,
            vis="quarantined" if placeholder else vis,
            allowed=[] if placeholder else allowed,
            qreason=placeholder or qreason,
            status="skipped",
            status_reason=reason[:200],
        )
        return {"status": outcome, "reason": reason}

    def _queue_read(source_id: str, kind: str, *, new: bool) -> None:
        image_off = (
            kind == KIND_IMAGE and not get_settings().brain_clickup_image_reading_enabled
        )
        if not enqueue_reads or vis == "quarantined" or image_off:
            return
        if new:
            insert_job(conn, "read_source", {"source_id": source_id}, lane=MAIN_LANE)
        elif not queue_unread(conn, source_id):
            reconsider_design_skip(conn, source_id)

    known = _handled_before(
        conn,
        cand,
        (parent_type, parent_id),
        {"scope": vis, "allowed": allowed, "reason": qreason},
    )
    if known is not None:
        status, reason, sha, source_id, stored_kind = known[:5]
        if status == "skipped":
            outcome = next(o for r, o in _SETTLED_SKIPS.items() if reason.startswith(r))
            return _skip(outcome, reason, sha)
    try:
        raw_bytes, dl_meta = safe_download_attachment(
            client,
            cand.url,
            refresh_url=refresh_url,
            max_bytes=max_bytes,
            allowed_hosts=allowed_hosts,
            resolver=resolver,
            check_only=known is not None,
        )
    except AttachmentAccessError as exc:
        from ops import intake_bridge

        reason = f"http_{exc.status_code}_denied"
        existing = conn.execute(
            "SELECT id::text FROM cmap.source "
            "WHERE origin = 'clickup' AND provider_workspace_id = %s "
            "AND provider_item_type = 'attachment' AND provider_item_id = %s "
            "AND retracted_at IS NULL",
            (cand.workspace_id, cand.provider_id),
        ).fetchone()
        withdrawn = set()
        if existing and not leave_shared_source(
            conn,
            existing[0],
            workspace_id=cand.workspace_id,
            item_type="attachment",
            provider_id=cand.provider_id,
        ):
            quarantine_or_revoke_source(conn, existing[0], reason)
            withdrawn.add(existing[0])
        shared = shared_source(conn, cand.workspace_id, "attachment", cand.provider_id)
        if shared and not leave_shared_source(
            conn,
            shared[0],
            workspace_id=cand.workspace_id,
            item_type="attachment",
            provider_id=cand.provider_id,
        ):
            quarantine_or_revoke_source(conn, shared[0], reason)
            withdrawn.add(shared[0])
        if withdrawn and intake_bridge.available(conn):
            for sid in sorted(withdrawn):
                intake_bridge.withdraw_source(conn, sid)
        _record_content_item(
            conn,
            cand,
            parent_type=parent_type,
            parent_id=parent_id,
            sha256=None,
            vis="quarantined",
            allowed=[],
            qreason=reason,
            status="quarantined",
            status_reason=reason,
        )
        return {"status": "quarantined", "reason": reason}
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 429):
            raise
        return _skip("failed", f"http_{exc.response.status_code}")
    except httpx.TransportError:
        return _skip("failed", "download_transport")
    except UnsafeDownloadError as exc:
        return _skip("rejected_unsafe", str(exc), placeholder=str(exc)[:200])

    if known is not None:
        conn.execute(
            "UPDATE cmap.clickup_content_item SET last_seen_at = now() "
            "WHERE workspace_id = %s AND item_type = 'attachment' AND provider_id = %s",
            (cand.workspace_id, cand.provider_id),
        )
        _queue_read(source_id, stored_kind, new=False)
        return {"status": "unchanged", "source_id": source_id, "sha256": sha}

    try:
        kind = detect_kind(cand.filename, raw_bytes[:4096])
    except DetectError as exc:
        return _skip(
            "skipped_unsupported",
            f"unsupported_kind:{exc}",
            hashlib.sha256(raw_bytes).hexdigest(),
        )

    sha = hashlib.sha256(raw_bytes).hexdigest()
    safe_name = posixpath.basename(cand.filename.replace("\\", "/")) or "attachment"
    storage_name = _safe_storage_name(cand.filename)
    upload_bytes = raw_bytes
    upload_kind = kind
    upload_ct = (
        cand.mimetype or dl_meta.get("content_type") or "application/octet-stream"
    )
    storage_path = f"clickup/attachments/{cand.workspace_id}/{sha}/{storage_name}"
    locator = dict(cand.locator)
    coverage: str | None = None

    def _stored(digest: str) -> bool:
        # Bytes already stored are reused under whatever key they have: keys
        # written before filename sanitization never match today's (#1104).
        return (
            conn.execute(
                "SELECT 1 FROM cmap.source "
                "WHERE sha256 = %s AND retracted_at IS NULL LIMIT 1",
                (digest,),
            ).fetchone()
            is not None
        )

    # Text copies stored before #2044 carry the digest of the PDF they came from.
    # Relabel this one, or it counts as the stored PDF and is never replaced (#1108).
    conn.execute(
        "UPDATE cmap.source SET sha256 = %s WHERE sha256 = %s "
        "AND retracted_at IS NULL AND right(storage_path, %s) = %s",
        (f"extracted:{sha}", sha, len(EXTRACTED_PDF_SUFFIX), EXTRACTED_PDF_SUFFIX),
    )
    too_large = len(raw_bytes) > MAX_RAW_STORAGE_BYTES
    if not too_large and not _stored(sha):
        try:
            storage_mod.get_storage().upload(storage_path, upload_bytes, upload_ct)
        except storage_mod.StoragePayloadTooLargeError:
            too_large = True
    source_sha = sha
    if too_large:
        if kind != "pdf":
            return _skip("skipped_oversized", "storage_size_limit_exceeded", sha)
        extracted = _extract_oversized_pdf_markdown(safe_name, raw_bytes)
        md_bytes, inspected, total_pages = extracted or (None, 0, 0)
        if md_bytes is None:
            return _skip(
                "skipped_oversized",
                "oversized_pdf_no_extractable_text"
                if inspected == total_pages
                else f"oversized_pdf_no_text_in_first_{inspected}_of_{total_pages}_pages",
                sha,
            )
        upload_bytes = md_bytes
        upload_kind = "text"
        # The stored file is the extracted text, so it carries its own digest: a
        # later upload of the real PDF must not be taken for a duplicate of it.
        source_sha = hashlib.sha256(md_bytes).hexdigest()
        storage_path = (
            f"clickup/attachments/{cand.workspace_id}/{sha}/"
            f"{storage_name}{EXTRACTED_PDF_SUFFIX}"
        )
        locator["extracted_from_oversized_pdf"] = True
        locator["page_count"] = total_pages
        locator["pages_inspected"] = inspected
        if inspected < total_pages:
            coverage = f"partial_pdf_text:{inspected}_of_{total_pages}_pages"
        if not _stored(source_sha):
            try:
                storage_mod.get_storage().upload(
                    storage_path, md_bytes, "text/markdown; charset=utf-8"
                )
            except storage_mod.StoragePayloadTooLargeError:
                return _skip("skipped_oversized", "storage_size_limit_exceeded", sha)

    outcome, source_id = upsert_provider_source(
        conn,
        origin="clickup",
        workspace_id=cand.workspace_id,
        item_type="attachment",
        provider_id=cand.provider_id,
        provider_version=sha[:16],
        kind=upload_kind,
        title=f"ClickUp attachment: {safe_name}"[:240],
        original_filename=safe_name,
        storage_path=storage_path,
        sha256=source_sha,
        size_bytes=len(upload_bytes),
        map_eligible=(vis == "workspace"),
        visibility_scope=vis,
        allowed_employee_ids=allowed,
        quarantine_reason=qreason,
        parent_type=parent_type,
        parent_id=parent_id,
        surface=cand.surface,
        locator=locator,
    )
    _record_content_item(
        conn,
        cand,
        parent_type=parent_type,
        parent_id=parent_id,
        sha256=sha,
        vis=vis,
        allowed=allowed,
        qreason=qreason,
        status="quarantined" if vis == "quarantined" else "ready",
        status_reason=qreason or coverage,
        source_id=source_id,
    )
    clickup_image_disabled = (
        upload_kind == KIND_IMAGE
        and not get_settings().brain_clickup_image_reading_enabled
    )
    if clickup_image_disabled and vis != "quarantined":
        conn.execute(
            "UPDATE cmap.source SET read_state = 'skipped', read_error = %s "
            "WHERE id = %s AND NOT EXISTS "
            "(SELECT 1 FROM cmap.chunk WHERE source_id = %s)",
            (CLICKUP_IMAGE_DISABLED_REASON, source_id, source_id),
        )
    _queue_read(source_id, upload_kind, new=outcome in ("created", "versioned"))

    return {"status": outcome, "source_id": source_id, "sha256": sha}
