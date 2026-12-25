"""Private counts-only ClickUp workspace inventory (plan_clickup_content_recovery.md Step 1).

Run from ``apps/brain``:
``uv run python -m brain.intake.clickup_inventory --private-out <path> --summary-out <path>``

Enumerates accessible ClickUp v3 Docs and nested pages, v2 workspace tasks
(open, closed, archived, subtasks), space/folder/list privacy metadata, custom
fields, and attachment surfaces (task details, comments, comment replies,
Doc pages, and file-valued custom fields). Optionally compares read-only
against Oracle ``cmap.*`` tables.

Privacy invariant:
- Standard output and ``--summary-out`` contain ONLY aggregate counts, HTTP
  status tallies, redacted JSON key shapes, and non-identifying distributions.
- Real IDs, titles, ACL details, field labels, and parent links are written
  ONLY to ``--private-out`` when explicitly requested.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import psycopg

from brain.config import get_settings
from brain.db import NETWORK_LIMITS
from brain.graph_ms import get_retry
from brain.intake.clickup import workspace_tasks
from brain.intake.sizing import CLICKUP, task_comments

CLICKUP_V3 = "https://api.clickup.com/api/v3"

_MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\((https?://[^)\s]+)\)")
_HTML_URL_RE = re.compile(r"""(?:src|href)=["'](https?://[^"']+)["']""", re.IGNORECASE)
_RAW_URL_RE = re.compile(r"""https?://[^\s<>"')\]]+""")

_EXPIRING_QUERY_KEYS = frozenset(
    {
        "expires",
        "x-amz-expires",
        "x-amz-signature",
        "x-amz-credential",
        "signature",
        "policy",
        "key-pair-id",
        "token",
        "sig",
        "se",
        "sp",
        "sv",
    }
)


def extract_schema_shape(value: Any, *, max_depth: int = 4) -> Any:
    """Return structural key/type shape of ``value`` with zero concrete values."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if isinstance(value, str):
        return "str"
    if max_depth <= 0:
        return type(value).__name__
    if isinstance(value, list):
        if not value:
            return []
        merged: list[Any] = []
        for item in value[:5]:
            shape = extract_schema_shape(item, max_depth=max_depth - 1)
            if shape not in merged:
                merged.append(shape)
        return merged[:2]
    if isinstance(value, dict):
        return {
            str(k): extract_schema_shape(v, max_depth=max_depth - 1)
            for k, v in sorted(value.items())
        }
    return type(value).__name__


def _extension_from_name_or_url(name: str | None, url: str | None) -> str:
    for candidate in (name, urlparse(url or "").path):
        if not candidate:
            continue
        base = posixpath.basename(candidate.strip())
        if "." in base and not base.startswith("."):
            ext = base.rsplit(".", 1)[-1].lower()
            if 1 <= len(ext) <= 12 and ext.isalnum():
                return f".{ext}"
    return "(none)"


def _is_expiring_url(url: str | None) -> bool:
    if not url:
        return False
    parsed = urlparse(url)
    keys = {k.lower() for k in parse_qs(parsed.query)}
    return bool(keys & _EXPIRING_QUERY_KEYS)


def _norm_label(value: str | None) -> str:
    return re.sub(r"\s+", " ", (value or "").strip().lower())


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _page_text_content(page: dict[str, Any]) -> str:
    for key in ("content", "text_content", "markdown", "html", "body"):
        val = page.get(key)
        if isinstance(val, str) and val.strip():
            return val
    return ""


def _extract_urls_from_text(text: str) -> list[str]:
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for regex in (_MD_LINK_RE, _HTML_URL_RE, _RAW_URL_RE):
        for match in regex.finditer(text):
            url = match.group(1) if match.lastindex else match.group(0)
            url = url.rstrip(".,;:)")
            if url not in seen:
                seen.add(url)
                found.append(url)
    return found


def _attachment_record(
    *,
    surface: str,
    parent_type: str,
    parent_id: str,
    task_id: str | None,
    raw: dict[str, Any] | None = None,
    att_id: str | None = None,
    filename: str | None = None,
    url: str | None = None,
    mimetype: str | None = None,
    size_bytes: int | None = None,
) -> dict[str, Any]:
    raw_dict = raw or {}
    resolved_url = (
        url
        or raw_dict.get("url")
        or raw_dict.get("url_w_query")
        or raw_dict.get("url_w_host")
        or raw_dict.get("thumbnail_large")
    )
    resolved_name = (
        filename
        or raw_dict.get("title")
        or raw_dict.get("name")
        or raw_dict.get("file_name")
        or raw_dict.get("filename")
    )
    resolved_id = att_id or (
        str(raw_dict["id"]) if raw_dict.get("id") is not None else None
    )
    parsed = urlparse(str(resolved_url or ""))
    host = parsed.netloc.lower() or "(none)"
    ext = _extension_from_name_or_url(
        str(resolved_name) if resolved_name else None,
        str(resolved_url) if resolved_url else None,
    )
    if resolved_id:
        unique_key = f"id:{resolved_id}"
    elif resolved_url:
        base_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        unique_key = f"url:{hashlib.sha256(base_url.encode()).hexdigest()}"
    else:
        unique_key = f"name:{_norm_label(str(resolved_name or ''))}"
    resolved_mime = mimetype or raw_dict.get("mimetype") or raw_dict.get("mime_type")
    if (
        not resolved_mime
        and isinstance(raw_dict.get("type"), str)
        and "/" in raw_dict["type"]
    ):
        resolved_mime = raw_dict["type"]
    resolved_size = size_bytes
    if resolved_size is None and raw_dict.get("size") is not None:
        resolved_size = _safe_int(raw_dict.get("size"), 0)
    return {
        "surface": surface,
        "parent_type": parent_type,
        "parent_id": parent_id,
        "task_id": task_id,
        "attachment_id": resolved_id,
        "unique_key": unique_key,
        "filename": str(resolved_name) if resolved_name else None,
        "extension": ext,
        "mimetype": str(resolved_mime) if resolved_mime else "(unknown)",
        "host": host,
        "expiring_url": _is_expiring_url(str(resolved_url) if resolved_url else None),
        "size_bytes": resolved_size,
        "has_url": bool(resolved_url),
        "schema_shape": extract_schema_shape(raw_dict) if raw_dict else None,
    }


def extract_comment_attachments(
    comment: dict[str, Any],
    *,
    task_id: str,
    surface: str,
) -> list[dict[str, Any]]:
    """Discover attachment/file/image/link descriptors inside a ClickUp comment or reply."""
    comment_id = str(comment.get("id") or "")
    out: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    def _add(rec: dict[str, Any]) -> None:
        dedupe = (rec["surface"], rec["parent_id"], rec["unique_key"])
        key = "|".join(dedupe)
        if key not in seen_keys:
            seen_keys.add(key)
            out.append(rec)

    for att in comment.get("attachments") or []:
        if isinstance(att, dict):
            _add(
                _attachment_record(
                    surface=surface,
                    parent_type=surface,
                    parent_id=comment_id,
                    task_id=task_id,
                    raw=att,
                )
            )
    segments = comment.get("comment")
    if isinstance(segments, list):
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            seg_type = str(seg.get("type") or "").lower()
            attrs = (
                seg.get("attributes") if isinstance(seg.get("attributes"), dict) else {}
            )
            if isinstance(seg.get("attachment"), dict):
                _add(
                    _attachment_record(
                        surface=surface,
                        parent_type=surface,
                        parent_id=comment_id,
                        task_id=task_id,
                        raw=seg["attachment"],
                    )
                )
            elif seg_type in {"attachment", "image", "file", "frame"}:
                payload = (
                    seg.get(seg_type) if isinstance(seg.get(seg_type), dict) else seg
                )
                _add(
                    _attachment_record(
                        surface=surface,
                        parent_type=surface,
                        parent_id=comment_id,
                        task_id=task_id,
                        raw=payload if isinstance(payload, dict) else seg,
                        url=attrs.get("url") or seg.get("url"),
                        filename=attrs.get("title") or attrs.get("name"),
                    )
                )
            elif isinstance(attrs, dict) and attrs.get("link"):
                link = str(attrs["link"])
                if "clickup" in link or "attachments" in link:
                    _add(
                        _attachment_record(
                            surface=surface,
                            parent_type=surface,
                            parent_id=comment_id,
                            task_id=task_id,
                            url=link,
                            filename=seg.get("text")
                            if isinstance(seg.get("text"), str)
                            else None,
                        )
                    )
    text = str(comment.get("comment_text") or "")
    for url in _extract_urls_from_text(text):
        if "clickup" in url or "attachments" in url or "amazonaws" in url:
            _add(
                _attachment_record(
                    surface=surface,
                    parent_type=surface,
                    parent_id=comment_id,
                    task_id=task_id,
                    url=url,
                )
            )
    return out


def extract_custom_field_attachments(
    task: dict[str, Any],
) -> list[dict[str, Any]]:
    """Discover file-valued custom fields on a ClickUp task."""
    tid = str(task.get("id") or "")
    out: list[dict[str, Any]] = []
    for cf in task.get("custom_fields") or []:
        if not isinstance(cf, dict):
            continue
        ctype = str(cf.get("type") or "").lower()
        val = cf.get("value")
        if ctype in {"attachment", "attachments", "file", "files"} or (
            isinstance(val, list)
            and any(
                isinstance(v, dict)
                and (v.get("url") or v.get("mimetype") or v.get("extension"))
                for v in val
            )
        ):
            items = (
                val
                if isinstance(val, list)
                else ([val] if isinstance(val, dict) else [])
            )
            for item in items:
                if isinstance(item, dict):
                    out.append(
                        _attachment_record(
                            surface="custom_field",
                            parent_type="task_custom_field",
                            parent_id=f"{tid}:{cf.get('id')}",
                            task_id=tid,
                            raw=item,
                        )
                    )
    return out


def _flatten_doc_pages(
    pages: list[dict[str, Any]],
    *,
    doc_id: str,
    parent_page_id: str | None = None,
    depth: int = 0,
) -> list[dict[str, Any]]:
    """Flatten nested ClickUp Doc page trees while preserving parent IDs and depth."""
    flat: list[dict[str, Any]] = []
    for page in pages:
        if not isinstance(page, dict):
            continue
        pid = str(page.get("id") or "")
        children = page.get("pages") if isinstance(page.get("pages"), list) else []
        child_records = _flatten_doc_pages(
            children,
            doc_id=doc_id,
            parent_page_id=pid or parent_page_id,
            depth=depth + 1,
        )
        text = _page_text_content(page)
        urls = _extract_urls_from_text(text)
        has_nonblank_descendant = any(
            not c["is_blank"] or c["has_nonblank_descendant"] for c in child_records
        )
        flat.append(
            {
                "doc_id": doc_id,
                "page_id": pid,
                "parent_page_id": str(
                    page.get("parent_page_id") or parent_page_id or ""
                )
                or None,
                "depth": depth,
                "name": page.get("name"),
                "archived": bool(page.get("archived")),
                "deleted": bool(page.get("deleted")),
                "protected": page.get("protected"),
                "creator_id": page.get("creator_id"),
                "date_created": page.get("date_created"),
                "date_updated": page.get("date_updated"),
                "date_edited": page.get("date_edited"),
                "char_count": len(text.strip()),
                "is_blank": not bool(text.strip()),
                "has_nonblank_descendant": has_nonblank_descendant,
                "child_count": len(children),
                "referenced_urls": urls,
                "schema_shape": extract_schema_shape(
                    {
                        k: v
                        for k, v in page.items()
                        if k not in {"pages", "content", "text_content"}
                    }
                ),
            }
        )
        flat.extend(child_records)
    return flat


def list_workspace_docs(
    client: httpx.Client,
    workspace_id: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Enumerate accessible current and archived Docs via ClickUp API v3."""
    docs: list[dict[str, Any]] = []
    seen_doc_ids: set[str] = set()
    status_counts: Counter[str] = Counter()
    errors: list[dict[str, Any]] = []

    for archived in ("false", "true"):
        cursor: str | None = None
        seen_cursors: set[str] = set()
        while True:
            params: dict[str, Any] = {
                "archived": archived,
                "deleted": "false",
                "limit": 100,
            }
            if cursor:
                params["next_cursor"] = cursor
            try:
                resp = get_retry(
                    client,
                    f"{CLICKUP_V3}/workspaces/{workspace_id}/docs",
                    params=params,
                )
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code
                status_counts[f"docs_list_http_{code}"] += 1
                if code in (403, 404):
                    errors.append(
                        {
                            "surface": "docs_list",
                            "workspace_id": workspace_id,
                            "archived": archived,
                            "status": code,
                        }
                    )
                    break
                raise
            body = resp.json()
            batch = body.get("docs") or body.get("data") or []
            for doc in batch:
                did = str(doc.get("id") or "")
                if not did or did in seen_doc_ids:
                    continue
                seen_doc_ids.add(did)
                doc_copy = dict(doc)
                doc_copy["_queried_archived"] = archived == "true"
                docs.append(doc_copy)
            next_cursor = body.get("next_cursor")
            if not next_cursor or not batch:
                break
            if next_cursor in seen_cursors:
                raise RuntimeError(
                    f"ClickUp v3 docs pagination cursor repeated: {next_cursor!r}"
                )
            seen_cursors.add(str(next_cursor))
            cursor = str(next_cursor)

    return docs, {
        "http_errors": dict(status_counts),
        "error_details": errors,
    }


def collect_doc_pages(
    client: httpx.Client,
    workspace_id: str,
    doc: dict[str, Any],
) -> dict[str, Any]:
    """Fetch page listing and full nested pages for one ClickUp Doc."""
    doc_id = str(doc["id"])
    listing_ids: list[str] = []
    listing_error: int | None = None
    pages_error: int | None = None
    denied_page_ids: list[dict[str, Any]] = []
    flat_pages: list[dict[str, Any]] = []

    try:
        listing_resp = get_retry(
            client,
            f"{CLICKUP_V3}/workspaces/{workspace_id}/docs/{doc_id}/page_listing",
        ).json()
        raw_listing = (
            listing_resp
            if isinstance(listing_resp, list)
            else (listing_resp.get("pages") or listing_resp.get("data") or [])
        )

        def _collect_ids(nodes: list[dict[str, Any]]) -> None:
            for node in nodes:
                if isinstance(node, dict):
                    if node.get("id"):
                        listing_ids.append(str(node["id"]))
                    if isinstance(node.get("pages"), list):
                        _collect_ids(node["pages"])

        if isinstance(raw_listing, list):
            _collect_ids(raw_listing)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in (403, 404):
            raise
        listing_error = exc.response.status_code

    try:
        pages_resp = get_retry(
            client,
            f"{CLICKUP_V3}/workspaces/{workspace_id}/docs/{doc_id}/pages",
            params={"max_page_depth": -1, "content_format": "text/md"},
        ).json()
        raw_pages = (
            pages_resp
            if isinstance(pages_resp, list)
            else (pages_resp.get("pages") or pages_resp.get("data") or [])
        )
        if isinstance(raw_pages, list):
            flat_pages = _flatten_doc_pages(raw_pages, doc_id=doc_id)
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code not in (403, 404):
            raise
        pages_error = exc.response.status_code

    seen_page_ids = {p["page_id"] for p in flat_pages if p["page_id"]}
    missing_from_tree = [pid for pid in listing_ids if pid not in seen_page_ids]
    for pid in missing_from_tree:
        try:
            page_obj = get_retry(
                client,
                f"{CLICKUP_V3}/workspaces/{workspace_id}/docs/{doc_id}/pages/{pid}",
                params={"content_format": "text/md"},
            ).json()
            if isinstance(page_obj, dict):
                flat_pages.extend(_flatten_doc_pages([page_obj], doc_id=doc_id))
                seen_page_ids.add(pid)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (403, 404):
                raise
            denied_page_ids.append(
                {
                    "doc_id": doc_id,
                    "page_id": pid,
                    "status": exc.response.status_code,
                }
            )

    page_attachments: list[dict[str, Any]] = []
    for p in flat_pages:
        for url in p["referenced_urls"]:
            parsed = urlparse(url)
            if (
                "clickup" in parsed.netloc.lower()
                or "amazonaws" in parsed.netloc.lower()
                or _extension_from_name_or_url(None, url) != "(none)"
            ):
                page_attachments.append(
                    _attachment_record(
                        surface="doc_page",
                        parent_type="doc_page",
                        parent_id=f"{doc_id}:{p['page_id']}",
                        task_id=None,
                        url=url,
                    )
                )

    return {
        "doc": {
            "id": doc_id,
            "workspace_id": workspace_id,
            "name": doc.get("name"),
            "archived": bool(doc.get("archived") or doc.get("_queried_archived")),
            "deleted": bool(doc.get("deleted")),
            "parent": doc.get("parent"),
            "public": doc.get("public"),
            "protected": doc.get("protected"),
            "type": doc.get("type"),
            "creator": doc.get("creator"),
            "date_created": doc.get("date_created"),
            "date_updated": doc.get("date_updated"),
            "schema_shape": extract_schema_shape(doc),
        },
        "listing_count": len(listing_ids),
        "listing_error": listing_error,
        "pages_error": pages_error,
        "denied_pages": denied_page_ids,
        "pages": flat_pages,
        "attachments": page_attachments,
    }


def _fetch_comment_replies(
    client: httpx.Client,
    comment_id: str,
) -> tuple[list[dict[str, Any]], int | None]:
    try:
        resp = get_retry(client, f"{CLICKUP}/comment/{comment_id}/reply").json()
        return list(resp.get("comments") or []), None
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (403, 404):
            return [], exc.response.status_code
        raise


def inspect_oracle_db(
    database_url: str,
    *,
    clickup_task_ids: set[str],
    attachment_filenames: set[str],
    doc_names: set[str],
) -> dict[str, Any]:
    """Read-only comparison of ClickUp inventory against Oracle ``cmap.*`` tables."""
    with psycopg.connect(database_url, **NETWORK_LIMITS) as conn:
        # Per transaction: a session setting outlives us on a shared pooler connection.
        conn.read_only = True
        intake_items_total, intake_tasks_distinct = conn.execute(
            "SELECT count(*), count(DISTINCT thread_key) FROM cmap.intake_item "
            "WHERE origin = 'clickup' AND retracted_at IS NULL"
        ).fetchone()
        stored_task_ids = {
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT thread_key FROM cmap.intake_item "
                "WHERE origin = 'clickup' AND retracted_at IS NULL"
            ).fetchall()
        }
        thread_counts = conn.execute(
            "SELECT verdict, count(*), count(source_id) FROM cmap.intake_thread "
            "WHERE origin = 'clickup' GROUP BY verdict ORDER BY verdict"
        ).fetchall()
        source_states = conn.execute(
            "SELECT read_state, retracted_at IS NOT NULL AS retracted, count(*) "
            "FROM cmap.source WHERE origin = 'clickup' "
            "GROUP BY 1, 2 ORDER BY 1, 2"
        ).fetchall()
        activity_sources = conn.execute(
            "SELECT count(*), count(*) FILTER (WHERE retracted_at IS NULL) "
            "FROM cmap.source WHERE origin = 'clickup_activity'"
        ).fetchone()

        other_sources = conn.execute(
            "SELECT id::text, origin, title, original_filename, sha256 "
            "FROM cmap.source "
            "WHERE retracted_at IS NULL AND COALESCE(origin, '') NOT IN ('clickup', 'clickup_activity')"
        ).fetchall()
        doc_norm = {_norm_label(n) for n in doc_names if _norm_label(n)}
        att_norm = {_norm_label(n) for n in attachment_filenames if _norm_label(n)}
        matched_doc_sources: list[dict[str, Any]] = []
        matched_att_sources: list[dict[str, Any]] = []
        for sid, origin, title, orig_fn, sha in other_sources:
            tnorm = _norm_label(title)
            fnorm = _norm_label(orig_fn)
            if tnorm in doc_norm or fnorm in doc_norm:
                matched_doc_sources.append(
                    {"source_id": sid, "origin": origin, "sha256": sha}
                )
            if tnorm in att_norm or fnorm in att_norm:
                matched_att_sources.append(
                    {"source_id": sid, "origin": origin, "sha256": sha}
                )

        capture_rows = conn.execute(
            "SELECT complete, suppressed, count(*), "
            "count(*) FILTER (WHERE source_id IS NOT NULL) "
            "FROM cmap.clickup_process_capture GROUP BY 1, 2 ORDER BY 1 NULLS LAST, 2"
        ).fetchall()
        capture_reasons = conn.execute(
            "SELECT COALESCE(context->>'reason', context->>'incomplete_reason', "
            "context->>'bucket', context->>'status', '(none)') AS reason, count(*) "
            "FROM cmap.clickup_process_capture WHERE complete IS NOT TRUE "
            "GROUP BY 1 ORDER BY 2 DESC"
        ).fetchall()
        event_kinds = conn.execute(
            "SELECT kind, count(*), count(DISTINCT task_id) "
            "FROM cmap.clickup_task_event GROUP BY kind ORDER BY kind"
        ).fetchall()

    return {
        "intake_items_active": int(intake_items_total),
        "intake_tasks_distinct": int(intake_tasks_distinct),
        "live_tasks_in_intake": len(clickup_task_ids & stored_task_ids),
        "live_tasks_missing_from_intake": len(clickup_task_ids - stored_task_ids),
        "intake_tasks_missing_from_live": len(stored_task_ids - clickup_task_ids),
        "intake_threads_by_verdict": [
            {"verdict": v, "count": int(c), "with_source": int(s)}
            for v, c, s in thread_counts
        ],
        "sources_clickup_by_state": [
            {"read_state": rs, "retracted": bool(ret), "count": int(c)}
            for rs, ret, c in source_states
        ],
        "sources_clickup_activity": {
            "total": int(activity_sources[0]),
            "active": int(activity_sources[1]),
        },
        "other_origin_overlap_counts": {
            "non_clickup_active_sources": len(other_sources),
            "doc_name_matches": len(matched_doc_sources),
            "attachment_name_matches": len(matched_att_sources),
        },
        "private_other_origin_matches": {
            "doc_matches": matched_doc_sources,
            "attachment_matches": matched_att_sources,
        },
        "process_capture_breakdown": [
            {
                "complete": comp,
                "suppressed": bool(supp),
                "count": int(cnt),
                "with_source": int(ws),
            }
            for comp, supp, cnt, ws in capture_rows
        ],
        "process_capture_incomplete_reasons": [
            {"reason": reason, "count": int(cnt)} for reason, cnt in capture_reasons
        ],
        "task_events_by_kind": [
            {"kind": k, "events": int(ev), "tasks": int(t)} for k, ev, t in event_kinds
        ],
    }


@dataclass
class InventoryResult:
    summary: dict[str, Any]
    private: dict[str, Any] = field(default_factory=dict)


def _select_sample_tasks(
    tasks: list[dict[str, Any]], limit: int
) -> list[dict[str, Any]]:
    if limit <= 0 or len(tasks) <= limit:
        return tasks
    prioritized: list[dict[str, Any]] = []
    seen: set[str] = set()
    # Stratify by list first, prioritizing tasks that already signal attachments or subtasks.
    by_list: dict[str, list[dict[str, Any]]] = {}
    for t in tasks:
        lid = str((t.get("list") or {}).get("id") or "(none)")
        by_list.setdefault(lid, []).append(t)
    for bucket in by_list.values():
        bucket.sort(
            key=lambda t: (
                0 if t.get("attachments") else 1,
                0 if t.get("parent") else 1,
                0
                if any(
                    cf.get("value") is not None for cf in (t.get("custom_fields") or [])
                )
                else 1,
                str(t.get("id") or ""),
            )
        )
    round_idx = 0
    while len(prioritized) < limit:
        added = False
        for lid in sorted(by_list):
            bucket = by_list[lid]
            if round_idx < len(bucket):
                t = bucket[round_idx]
                tid = str(t.get("id") or "")
                if tid not in seen:
                    seen.add(tid)
                    prioritized.append(t)
                    added = True
                    if len(prioritized) >= limit:
                        break
        if not added:
            break
        round_idx += 1
    return prioritized


def collect_inventory(  # noqa: C901 - over the limit before the check existed
    client: httpx.Client,
    *,
    sample_details: int = 60,
    full_details: bool = False,
    database_url: str | None = None,
) -> InventoryResult:
    """Collect a full read-only inventory of ClickUp Docs, pages, tasks, fields, and attachments."""
    teams = get_retry(client, f"{CLICKUP}/team").json().get("teams") or []
    workspace_ids = [str(t["id"]) for t in teams if t.get("id") is not None]

    docs_private: list[dict[str, Any]] = []
    pages_private: list[dict[str, Any]] = []
    doc_errors: list[dict[str, Any]] = []
    all_attachments: list[dict[str, Any]] = []

    doc_counts = Counter[str]()
    page_counts = Counter[str]()
    doc_schema_shapes: list[Any] = []
    page_schema_shapes: list[Any] = []

    for wid in workspace_ids:
        raw_docs, list_diag = list_workspace_docs(client, wid)
        doc_errors.extend(list_diag["error_details"])
        for k, v in list_diag["http_errors"].items():
            doc_counts[k] += v
        for doc in raw_docs:
            doc_bundle = collect_doc_pages(client, wid, doc)
            dmeta = doc_bundle["doc"]
            docs_private.append(dmeta)
            doc_counts["total_docs"] += 1
            if dmeta["archived"]:
                doc_counts["archived_docs"] += 1
            else:
                doc_counts["current_docs"] += 1
            if dmeta.get("public"):
                doc_counts["public_docs"] += 1
            if dmeta.get("protected"):
                doc_counts["protected_docs"] += 1
            if doc_bundle["listing_error"]:
                doc_counts[f"page_listing_http_{doc_bundle['listing_error']}"] += 1
            if doc_bundle["pages_error"]:
                doc_counts[f"pages_fetch_http_{doc_bundle['pages_error']}"] += 1
            page_counts["denied_pages"] += len(doc_bundle["denied_pages"])
            doc_errors.extend(doc_bundle["denied_pages"])

            if (
                len(doc_schema_shapes) < 2
                and dmeta["schema_shape"] not in doc_schema_shapes
            ):
                doc_schema_shapes.append(dmeta["schema_shape"])

            doc_nonblank = 0
            for p in doc_bundle["pages"]:
                pages_private.append(p)
                page_counts["total_pages"] += 1
                if p["is_blank"]:
                    page_counts["blank_pages"] += 1
                    if p["has_nonblank_descendant"]:
                        page_counts["blank_containers_with_nonblank_descendants"] += 1
                else:
                    page_counts["nonblank_pages"] += 1
                    doc_nonblank += 1
                if p.get("protected"):
                    page_counts["protected_pages"] += 1
                if p.get("archived"):
                    page_counts["archived_pages"] += 1
                if p["depth"] > 0:
                    page_counts["nested_pages"] += 1
                if (
                    len(page_schema_shapes) < 2
                    and p["schema_shape"] not in page_schema_shapes
                ):
                    page_schema_shapes.append(p["schema_shape"])
            if doc_nonblank > 0:
                doc_counts["nonempty_docs"] += 1
            else:
                doc_counts["empty_docs"] += 1
            all_attachments.extend(doc_bundle["attachments"])

    # --- Tasks & custom fields across workspaces ---
    tasks_by_id: dict[str, dict[str, Any]] = {}
    task_counts = Counter[str]()
    custom_field_type_counts: Counter[str] = Counter()
    custom_field_populated_counts: Counter[str] = Counter()
    custom_field_lists: dict[str, set[str]] = {}
    custom_field_shapes: dict[str, Any] = {}
    list_ids: set[str] = set()
    folder_ids: set[str] = set()
    space_ids: set[str] = set()
    list_task_attachments_seen = 0

    for wid in workspace_ids:
        for task in workspace_tasks(client, wid):
            tid = str(task.get("id") or "")
            if not tid or tid in tasks_by_id:
                continue
            tasks_by_id[tid] = task
            task_counts["total_tasks"] += 1
            if task.get("archived"):
                task_counts["archived_tasks"] += 1
            else:
                task_counts["current_tasks"] += 1
            if task.get("parent"):
                task_counts["subtasks"] += 1
            if (task.get("text_content") or "").strip():
                task_counts["tasks_with_description"] += 1

            lid = str((task.get("list") or {}).get("id") or "")
            fid = str((task.get("folder") or {}).get("id") or "")
            sid = str((task.get("space") or {}).get("id") or "")
            if lid:
                list_ids.add(lid)
            if fid:
                folder_ids.add(fid)
            if sid:
                space_ids.add(sid)

            for att in task.get("attachments") or []:
                if isinstance(att, dict):
                    list_task_attachments_seen += 1
                    all_attachments.append(
                        _attachment_record(
                            surface="task_list_payload",
                            parent_type="task",
                            parent_id=tid,
                            task_id=tid,
                            raw=att,
                        )
                    )

            for cf in task.get("custom_fields") or []:
                if not isinstance(cf, dict):
                    continue
                cf_id = str(cf.get("id") or "")
                cf_type = str(cf.get("type") or "unknown")
                custom_field_type_counts[cf_type] += 1
                if cf_id:
                    custom_field_lists.setdefault(cf_id, set()).add(lid or "(none)")
                if cf_type not in custom_field_shapes:
                    custom_field_shapes[cf_type] = extract_schema_shape(cf)
                val = cf.get("value")
                populated = val is not None and val != "" and val != []
                if populated:
                    custom_field_populated_counts[cf_type] += 1
            all_attachments.extend(extract_custom_field_attachments(task))

    # --- Sampled or full task detail + comment + reply + container ACL probes ---
    all_tasks = list(tasks_by_id.values())
    sample = (
        all_tasks if full_details else _select_sample_tasks(all_tasks, sample_details)
    )
    detail_counts = Counter[str]()
    task_detail_shapes: list[Any] = []
    comment_shapes: list[Any] = []
    reply_shapes: list[Any] = []
    task_detail_records: list[dict[str, Any]] = []

    for task in sample:
        tid = str(task["id"])
        detail_counts["tasks_sampled"] += 1
        try:
            detail = get_retry(
                client,
                f"{CLICKUP}/task/{tid}",
                params={"include_subtasks": "true"},
            ).json()
            detail_counts["task_detail_200"] += 1
            if not task_detail_shapes:
                task_detail_shapes.append(extract_schema_shape(detail))
            detail_atts = detail.get("attachments") or []
            list_atts = task.get("attachments") or []
            if len(detail_atts) > len(list_atts):
                detail_counts["tasks_with_extra_attachments_in_detail"] += 1
            for att in detail_atts:
                if isinstance(att, dict):
                    all_attachments.append(
                        _attachment_record(
                            surface="task_detail",
                            parent_type="task",
                            parent_id=tid,
                            task_id=tid,
                            raw=att,
                        )
                    )
            for cf_att in extract_custom_field_attachments(detail):
                all_attachments.append(cf_att)
            task_detail_records.append(
                {
                    "task_id": tid,
                    "list_attachments": len(list_atts),
                    "detail_attachments": len(detail_atts),
                    "sharing": detail.get("sharing"),
                    "permission_level": detail.get("permission_level"),
                }
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (403, 404):
                raise
            detail_counts[f"task_detail_http_{exc.response.status_code}"] += 1

        try:
            comments = task_comments(client, tid)
            detail_counts["comments_tasks_200"] += 1
            detail_counts["comments_total"] += len(comments)
            for cm in comments:
                if not comment_shapes:
                    comment_shapes.append(extract_schema_shape(cm))
                all_attachments.extend(
                    extract_comment_attachments(cm, task_id=tid, surface="comment")
                )
                reply_count = _safe_int(cm.get("reply_count"), 0)
                if reply_count > 0 or cm.get("replies"):
                    replies, rep_err = _fetch_comment_replies(client, str(cm["id"]))
                    if rep_err:
                        detail_counts[f"replies_http_{rep_err}"] += 1
                    else:
                        detail_counts["replies_fetched"] += len(replies)
                        for rep in replies:
                            if not reply_shapes:
                                reply_shapes.append(extract_schema_shape(rep))
                            all_attachments.extend(
                                extract_comment_attachments(
                                    rep, task_id=tid, surface="reply"
                                )
                            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (403, 404):
                raise
            detail_counts[f"comments_http_{exc.response.status_code}"] += 1

    # --- Space / Folder / List privacy shape checks (bounded sample up to 10 each) ---
    container_acl_shapes: dict[str, Any] = {}
    container_acl_counts: Counter[str] = Counter()
    for kind, ids in (
        ("space", sorted(space_ids)[:10]),
        ("folder", sorted(folder_ids)[:10]),
        ("list", sorted(list_ids)[:10]),
    ):
        for cid in ids:
            try:
                obj = get_retry(client, f"{CLICKUP}/{kind}/{cid}").json()
                container_acl_counts[f"{kind}_200"] += 1
                if kind not in container_acl_shapes:
                    container_acl_shapes[kind] = extract_schema_shape(obj)
                if obj.get("private"):
                    container_acl_counts[f"{kind}_private_true"] += 1
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in (403, 404):
                    raise
                container_acl_counts[f"{kind}_http_{exc.response.status_code}"] += 1

    # --- Attachment reconciliation (occurrences vs unique files) ---
    surface_counts = Counter[str]()
    ext_counts = Counter[str]()
    host_counts = Counter[str]()
    mime_counts = Counter[str]()
    unique_keys: set[str] = set()
    expiring_count = 0
    for att in all_attachments:
        surface_counts[att["surface"]] += 1
        ext_counts[att["extension"]] += 1
        host_counts[att["host"]] += 1
        mime_counts[att["mimetype"]] += 1
        unique_keys.add(att["unique_key"])
        if att["expiring_url"]:
            expiring_count += 1

    db_report: dict[str, Any] | None = None
    private_other_matches: dict[str, Any] = {}
    if database_url:
        db_full = inspect_oracle_db(
            database_url,
            clickup_task_ids=set(tasks_by_id),
            attachment_filenames={
                str(a["filename"]) for a in all_attachments if a.get("filename")
            },
            doc_names={str(d["name"]) for d in docs_private if d.get("name")},
        )
        private_other_matches = db_full.pop("private_other_origin_matches", {})
        db_report = db_full

    summary = {
        "generated_at_utc": datetime.now(UTC).isoformat(),
        "workspaces_count": len(workspace_ids),
        "docs": dict(doc_counts),
        "pages": dict(page_counts),
        "tasks": {
            **dict(task_counts),
            "distinct_spaces": len(space_ids),
            "distinct_folders": len(folder_ids),
            "distinct_lists": len(list_ids),
            "list_payload_attachments": list_task_attachments_seen,
        },
        "custom_fields": {
            "distinct_field_ids": len(custom_field_lists),
            "multi_list_field_ids": sum(
                1 for lists in custom_field_lists.values() if len(lists) > 1
            ),
            "occurrences_by_type": dict(custom_field_type_counts),
            "populated_by_type": dict(custom_field_populated_counts),
        },
        "sampled_details": dict(detail_counts),
        "containers": dict(container_acl_counts),
        "attachments": {
            "total_occurrences": len(all_attachments),
            "unique_files": len(unique_keys),
            "expiring_urls": expiring_count,
            "by_surface": dict(surface_counts),
            "by_extension": dict(ext_counts),
            "by_host": dict(host_counts),
            "by_mimetype": dict(mime_counts),
        },
        "schema_shapes": {
            "doc": doc_schema_shapes[:1],
            "page": page_schema_shapes[:1],
            "task_detail": task_detail_shapes[:1],
            "comment": comment_shapes[:1],
            "reply": reply_shapes[:1],
            "custom_fields_by_type": custom_field_shapes,
            "containers": container_acl_shapes,
        },
        "db_comparison": db_report,
    }
    private_data = {
        "generated_at_utc": summary["generated_at_utc"],
        "workspace_ids": workspace_ids,
        "docs": docs_private,
        "pages": pages_private,
        "doc_errors": doc_errors,
        "task_detail_records": task_detail_records,
        "attachments": all_attachments,
        "other_origin_matches": private_other_matches,
    }
    return InventoryResult(summary=summary, private=private_data)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Read-only private ClickUp inventory.")
    ap.add_argument("--sample-details", type=int, default=60)
    ap.add_argument("--full-details", action="store_true")
    ap.add_argument("--skip-db", action="store_true")
    ap.add_argument("--private-out", type=Path)
    ap.add_argument("--summary-out", type=Path)
    args = ap.parse_args(argv)

    settings = get_settings()
    token = settings.clickup_api_token or os.environ.get("CLICKUP_API_TOKEN")
    if not token:
        raise SystemExit("CLICKUP_API_TOKEN is not set")
    db_url = (
        None
        if args.skip_db
        else (settings.database_url or os.environ.get("DATABASE_URL"))
    )

    with httpx.Client(headers={"Authorization": token}, timeout=60) as client:
        result = collect_inventory(
            client,
            sample_details=args.sample_details,
            full_details=args.full_details,
            database_url=db_url,
        )

    if args.private_out:
        args.private_out.parent.mkdir(parents=True, exist_ok=True)
        args.private_out.write_text(
            json.dumps(result.private, indent=2, default=str), encoding="utf-8"
        )
    summary_json = json.dumps(result.summary, indent=2, default=str)
    if args.summary_out:
        args.summary_out.parent.mkdir(parents=True, exist_ok=True)
        args.summary_out.write_text(summary_json, encoding="utf-8")
    print(summary_json)


if __name__ == "__main__":
    main()
