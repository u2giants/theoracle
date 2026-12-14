"""Files on mail and Teams messages (#768 B3).

A sweep finds collected messages that carry files, reads each file from
Microsoft Graph only (never an arbitrary host), inspects the untrusted bytes in
memory, screens them for credentials (B2) and only then stores them as a
``cmap.source`` the normal reader extracts with page and cell references.

Rules:
- Actual type must match the name; archives are bounded in members, expansion
  and depth (no nested archives); encrypted, macro-bearing or unsupported
  files are not stored and become a visible gap on ``cmap.message_file``.
- Links are never followed except tenant SharePoint/OneDrive files, which are
  read through Graph under the collector's existing authorization.
- Identical bytes are stored once; every message carrying them is a separate
  parent link. A file stays usable only while at least one parent message is
  live, so withdrawing the original never hides a forwarded copy and
  withdrawing every copy retracts the file.
- A later file with the same name in the same conversation and different bytes
  is linked to the earlier one as its revision.

Users never see these files; only Brain answers use them.
"""

from __future__ import annotations

import base64
import hashlib
import io
import logging
import posixpath
import re
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import chain
from typing import Any
from urllib.parse import quote, urlparse
from xml.etree import ElementTree

import httpx

from brain import storage as storage_mod
from brain.graph_ms import GRAPH, GraphPagingError, graph_pages
from brain.intake.screen import contains_secret
from brain.read.detect import (
    KIND_DOCX,
    KIND_IMAGE,
    KIND_PDF,
    KIND_PPTX,
    KIND_TEXT,
    KIND_TRANSCRIPT,
    KIND_XLSX,
    MAX_ARCHIVE_MEMBERS,
    MAX_ARCHIVE_RATIO,
    MAX_ARCHIVE_UNCOMPRESSED_BYTES,
    MAX_OFFICE_UNCOMPRESSED_BYTES,
    DetectError,
    check_image_bounds,
    detect_kind,
)
from brain.read.local_image import LocalImageReadError, local_image_text
from brain.visibility import upsert_provider_source

logger = logging.getLogger(__name__)

ORIGINS = ("email", "teams_chat")
WORKSPACE = "graph"
ITEM_TYPE = "attachment"
MAX_FILE_BYTES = 45 * 1024 * 1024
MAX_PDF_PROBE_PAGES = 200
MAX_ATTEMPTS = 3

_CFB_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # OLE: legacy Office or password-protected OOXML
_ARCHIVE_EXT = {
    ".zip",
    ".7z",
    ".rar",
    ".gz",
    ".tgz",
    ".tar",
    ".bz2",
    ".xz",
    ".cab",
    ".iso",
    ".jar",
}
_EXECUTABLE_EXT = {
    ".exe",
    ".dll",
    ".js",
    ".vbs",
    ".vbe",
    ".ps1",
    ".bat",
    ".cmd",
    ".scr",
    ".lnk",
    ".hta",
    ".msi",
    ".com",
    ".jse",
    ".wsf",
    ".sh",
}
_ACTIVE_PART = re.compile(r"(?i)(vbaproject\.bin|vbadata\.xml|/activex/|macrosheets/)")
_HOSTED_SRC = re.compile(
    r'src="(https://graph\.microsoft\.com/v1\.0/[^"]+/hostedContents/[^"]+/\$value)"'
)
_SHAREPOINT_HOST = re.compile(r"(?i)^[a-z0-9-]+(?:-my)?\.sharepoint\.com$")

# Gap reasons. ``fetch_failed`` is the only one retried.
GAP_SECRET = "secret"
GAP_OVERSIZED = "oversized"
GAP_EMPTY = "empty"
GAP_TYPE_MISMATCH = "type_mismatch"
GAP_UNSUPPORTED = "unsupported_type"
GAP_ENCRYPTED = "encrypted"
GAP_ACTIVE = "active_content"
GAP_NESTED = "nested_archive"
GAP_EXPANSION = "archive_expansion"
GAP_OVERSIZED_IMAGE = "oversized_image"
GAP_UNREADABLE = "unreadable"
GAP_EXTERNAL = "external_link_not_fetched"
GAP_ATTACHED_MESSAGE = "attached_message"
GAP_DENIED = "access_denied"
GAP_FETCH = "fetch_failed"


@dataclass
class Inspection:
    sha256: str
    kind: str | None = None
    gap: str | None = None


@dataclass
class FileRef:
    """One file named on a message; ``url`` is always a Graph URL or a SharePoint web URL."""

    file_ref: str
    surface: str  # attachment | inline | reference | hosted
    name: str
    url: str | None = None
    gap: str | None = None


# ---------------------------------------------------------------- inspection


def _ext(name: str) -> str:
    base = posixpath.basename((name or "").replace("\\", "/"))
    dot = base.rfind(".")
    return base[dot:].lower() if dot > 0 else ""


def _zip_gap(data: bytes, *, outer_is_archive: bool) -> tuple[str | None, str]:
    """Check a zip container in memory; return ``(gap, probe_text)``."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        infos = zf.infolist()
    except (zipfile.BadZipFile, ValueError, OSError):
        return GAP_UNREADABLE, ""
    if len(infos) > (MAX_ARCHIVE_MEMBERS if outer_is_archive else 2000):
        return GAP_EXPANSION, ""
    total = sum(i.file_size for i in infos)
    packed = max(1, sum(i.compress_size for i in infos))
    if outer_is_archive and (
        total > MAX_ARCHIVE_UNCOMPRESSED_BYTES or total / packed > MAX_ARCHIVE_RATIO
    ):
        return GAP_EXPANSION, ""
    if total > MAX_OFFICE_UNCOMPRESSED_BYTES:
        return GAP_EXPANSION, ""
    parts: list[str] = []
    for info in infos:
        if info.flag_bits & 0x1:
            return GAP_ENCRYPTED, ""
        name = info.filename
        if _ACTIVE_PART.search("/" + name):
            return GAP_ACTIVE, ""
        ext = _ext(name)
        if outer_is_archive and ext in _EXECUTABLE_EXT:
            return GAP_ACTIVE, ""
        if info.is_dir():
            continue
        with zf.open(info) as fh:
            body = fh.read(info.file_size + 1)
        if outer_is_archive and (ext in _ARCHIVE_EXT or body[:4] == b"PK\x03\x04"):
            # Office files inside an archive are zips too: one level only.
            return GAP_NESTED, ""
        if outer_is_archive:
            member = inspect_untrusted(name, body, max_bytes=MAX_ARCHIVE_UNCOMPRESSED_BYTES)
            if member.gap and member.gap != GAP_EMPTY:
                return member.gap, ""
        elif "/media/" in name.lower():
            parts.append(local_image_text(body))
        elif name.lower().endswith((".xml", ".rels")):
            parts.append(body.decode("utf-8", "strict"))
            xml = ElementTree.fromstring(body)
            parts.extend(xml.itertext())
            parts.append("".join(xml.itertext()))
            for element in xml.iter():
                parts.extend(element.attrib.values())
        elif not name.lower().endswith(".bin"):
            parts.append(body.decode("utf-8", "strict"))
        else:
            return GAP_UNSUPPORTED, ""
        parts.append(name)
    return None, "\n".join(parts)


def _pdf_probe(data: bytes) -> tuple[str | None, str]:
    if b"/Encrypt" in data:
        return GAP_ENCRYPTED, ""
    import pypdfium2 as pdfium  # noqa: PLC0415

    from brain.read.pdf import RENDER_DPI, _render_page_png, graphic_share
    from brain.read.pdfium_lock import pdfium_lock  # noqa: PLC0415

    with pdfium_lock:
        doc = None
        try:
            doc = pdfium.PdfDocument(data)
            if doc.count_attachments():
                return GAP_NESTED, ""
            out = list(doc.get_metadata_dict().values())
            if len(doc) > MAX_PDF_PROBE_PAGES:
                return GAP_OVERSIZED, ""
            for idx in range(len(doc)):
                page = doc[idx]
                try:
                    tp = page.get_textpage()
                    try:
                        native = tp.get_text_range()
                        out.append(native)
                        if not native.strip() or graphic_share(page) > 0:
                            width, height = page.get_size()
                            if width * height * (RENDER_DPI / 72) ** 2 > 25_000_000:
                                return GAP_OVERSIZED_IMAGE, ""
                            out.append(local_image_text(_render_page_png(page)))
                    finally:
                        tp.close()
                finally:
                    page.close()
            return None, "\n".join(out)
        except pdfium.PdfiumError as exc:
            return (
                GAP_ENCRYPTED if "password" in str(exc).lower() else GAP_UNREADABLE
            ), ""
        finally:
            if doc is not None:
                doc.close()


def inspect_untrusted(
    name: str, data: bytes, *, max_bytes: int = MAX_FILE_BYTES
) -> Inspection:
    """Inspect untrusted file bytes in memory. Nothing is executed or fetched.

    Returns the kind the reader will use, or a gap reason. The extracted text
    (and the name) is screened for credentials here, before anything is stored.
    Optical text is extracted locally, before storage.
    """
    sha = hashlib.sha256(data).hexdigest()
    insp = Inspection(sha256=sha)
    if not data:
        insp.gap = GAP_EMPTY
        return insp
    if len(data) > max_bytes:
        insp.gap = GAP_OVERSIZED
        return insp
    if contains_secret(name, None):
        insp.gap = GAP_SECRET
        return insp
    ext = _ext(name)
    if data[:8] == _CFB_MAGIC:
        insp.gap = (
            GAP_ENCRYPTED if ext in {".docx", ".xlsx", ".pptx"} else GAP_UNSUPPORTED
        )
        return insp
    if ext in _EXECUTABLE_EXT or (ext in _ARCHIVE_EXT and ext != ".zip"):
        insp.gap = GAP_UNSUPPORTED
        return insp
    try:
        kind = detect_kind(name, data[:4096])
    except DetectError as exc:
        known = "unsupported file extension" not in str(exc)
        insp.gap = (
            GAP_OVERSIZED_IMAGE
            if "pixel" in str(exc).lower() or "dimension" in str(exc).lower()
            else GAP_TYPE_MISMATCH
            if known
            else GAP_UNSUPPORTED
        )
        return insp
    probe = ""
    try:
        if kind in (KIND_DOCX, KIND_XLSX, KIND_PPTX) or ext == ".zip":
            insp.gap, probe = _zip_gap(data, outer_is_archive=ext == ".zip")
        elif kind == KIND_PDF:
            insp.gap, probe = _pdf_probe(data)
        elif kind == KIND_IMAGE:
            try:
                check_image_bounds(data, allow_oversized_edge=True)
            except DetectError:
                insp.gap = GAP_OVERSIZED_IMAGE
                return insp
            probe = local_image_text(data)
        elif ext == ".key":
            insp.gap = GAP_UNSUPPORTED
        elif kind in (KIND_TEXT, KIND_TRANSCRIPT):
            from brain.read.pipeline import _decode_text

            probe = _decode_text(data)
    except (LocalImageReadError, UnicodeError, ElementTree.ParseError):
        insp.gap = GAP_UNREADABLE
    if insp.gap:
        return insp
    if probe and contains_secret(probe, None):
        insp.gap = GAP_SECRET
        return insp
    insp.kind = kind
    return insp


# ---------------------------------------------------------------- Graph reads


def _stream(
    client: httpx.Client, url: str, *, auth: bool = True, cap: int = MAX_FILE_BYTES
) -> bytes:
    req = client.build_request("GET", url)
    if not auth:
        req.headers.pop("Authorization", None)
    resp = client.send(req, stream=True)
    try:
        if resp.status_code in (401, 403, 404, 410):
            raise PermissionError(resp.status_code)
        resp.raise_for_status()
        buf = bytearray()
        for chunk in resp.iter_bytes():
            buf.extend(chunk)
            if len(buf) > cap:
                raise OverflowError
        return bytes(buf)
    finally:
        resp.close()


def _share_id(url: str) -> str:
    return "u!" + base64.urlsafe_b64encode(url.encode("utf-8")).decode("ascii").rstrip(
        "="
    )


def is_tenant_file_url(url: str | None) -> bool:
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return False
    return parsed.scheme == "https" and bool(
        _SHAREPOINT_HOST.match(parsed.hostname or "")
    )


def _fetch_shared(client: httpx.Client, url: str, cap: int) -> tuple[str, bytes]:
    """Read a tenant SharePoint/OneDrive file through Graph; never the web URL itself."""
    meta = client.get(
        f"{GRAPH}/shares/{_share_id(url)}/driveItem",
        params={"$select": "name,size,file,@microsoft.graph.downloadUrl"},
    )
    if meta.status_code in (401, 403, 404, 410):
        raise PermissionError(meta.status_code)
    meta.raise_for_status()
    body = meta.json()
    if int(body.get("size") or 0) > cap:
        raise OverflowError
    dl = body.get("@microsoft.graph.downloadUrl")
    if not dl or not is_tenant_file_url(dl):
        raise PermissionError(0)
    return str(body.get("name") or ""), _stream(client, dl, auth=False, cap=cap)


def mail_files(client: httpx.Client, mailbox: str, message_id: str) -> list[FileRef]:
    base = f"{GRAPH}/users/{quote(mailbox)}/messages/{quote(message_id, safe='')}/attachments"
    out: list[FileRef] = []
    try:
        for att in graph_pages(client, base, {"$select": "id,name,contentType,size,isInline"}, require_value=True):
            aid = str(att.get("id") or "")
            otype = str(att.get("@odata.type") or "")
            name = str(att.get("name") or "attachment")
            surface = "inline" if att.get("isInline") else "attachment"
            if otype.endswith("fileAttachment"):
                out.append(
                    FileRef(aid, surface, name, f"{base}/{quote(aid, safe='')}/$value")
                )
            elif otype.endswith("referenceAttachment"):
                full = client.get(f"{base}/{quote(aid, safe='')}")
                if full.status_code in (401, 403, 404, 410):
                    out.append(FileRef(aid, "reference", name, gap=GAP_DENIED))
                    continue
                full.raise_for_status()
                src = full.json().get("sourceUrl")
                out.append(
                    FileRef(
                        aid,
                        "reference",
                        name,
                        src,
                        None if is_tenant_file_url(src) else GAP_EXTERNAL,
                    )
                )
            else:
                out.append(FileRef(aid, surface, name, None, GAP_ATTACHED_MESSAGE))
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in (401, 403, 404, 410):
            raise PermissionError(exc.response.status_code) from exc
        raise
    return out


def teams_files(raw: dict[str, Any]) -> list[FileRef]:
    out: list[FileRef] = []
    for att in raw.get("attachments") or []:
        if att.get("contentType") != "reference":
            continue  # cards, quoted replies: not files
        url = att.get("contentUrl")
        out.append(
            FileRef(
                str(
                    att.get("id") or hashlib.sha256(str(url).encode()).hexdigest()[:32]
                ),
                "reference",
                str(att.get("name") or "file"),
                url,
                None if is_tenant_file_url(url) else GAP_EXTERNAL,
            )
        )
    for src in _HOSTED_SRC.findall(((raw.get("body") or {}).get("content")) or ""):
        hid = src.rsplit("/hostedContents/", 1)[1].split("/", 1)[0]
        out.append(FileRef(f"hosted:{hid}", "hosted", "", src))
    return out


def _sniff_image_name(data: bytes, file_ref: str) -> str:
    stem = re.sub(r"[^A-Za-z0-9]", "", file_ref)[-12:] or "image"
    if data.startswith(b"\x89PNG"):
        return f"image-{stem}.png"
    if data.startswith(b"\xff\xd8"):
        return f"image-{stem}.jpg"
    if data.startswith(b"GIF8"):
        return f"image-{stem}.gif"
    return f"image-{stem}.bin"


def fetch_bytes(
    client: httpx.Client, ref: FileRef, cap: int = MAX_FILE_BYTES
) -> tuple[str, bytes]:
    """Return ``(name, bytes)``; raises PermissionError / OverflowError / httpx errors."""
    if ref.surface == "reference":
        name, data = _fetch_shared(client, str(ref.url), cap)
        return ref.name or name, data
    url = str(ref.url or "")
    if not url.startswith(GRAPH + "/"):
        raise PermissionError(0)
    data = _stream(client, url, cap=cap)
    return (ref.name or _sniff_image_name(data, ref.file_ref)), data


# ---------------------------------------------------------------- storage


def name_key(name: str) -> str | None:
    base = posixpath.basename((name or "").replace("\\", "/")).strip().lower()
    return None if not base or contains_secret(base, None) else base[:200]


def _safe_storage_name(name: str) -> str:
    raw = posixpath.basename((name or "").replace("\\", "/"))
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", raw).strip("._")
    return (cleaned or "file")[:120]


def _record(
    conn: Any,
    origin: str,
    message_ref: str,
    thread_key: str,
    ref: FileRef,
    *,
    status: str,
    gap: str | None = None,
    sha: str | None = None,
    source_id: str | None = None,
    name: str | None = None,
) -> int:
    row = conn.execute(
        "INSERT INTO cmap.message_file (origin, message_ref, thread_key, file_ref, surface, "
        "name_key, sha256, status, gap_reason, source_id) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::uuid) "
        "ON CONFLICT (origin, message_ref, file_ref) DO UPDATE SET thread_key = EXCLUDED.thread_key, "
        "surface = EXCLUDED.surface, name_key = EXCLUDED.name_key, "
        "sha256 = EXCLUDED.sha256, status = EXCLUDED.status, gap_reason = EXCLUDED.gap_reason, "
        "source_id = EXCLUDED.source_id, revision_of = NULL, "
        "attempts = cmap.message_file.attempts + 1, updated_at = now() "
        "RETURNING attempts",
        (
            origin,
            message_ref,
            thread_key,
            ref.file_ref,
            ref.surface,
            name_key(name if name is not None else ref.name),
            sha,
            status,
            gap,
            source_id,
        ),
    ).fetchone()
    return int(row[0]) if row else MAX_ATTEMPTS


def _scope(
    conn: Any, origin: str, thread_key: str
) -> tuple[str, list[str], str | None]:
    if origin != "email":
        return "workspace", [], None
    from brain.intake.ingest import email_visibility  # noqa: PLC0415

    scope, allowed, reason = email_visibility(conn, thread_key, "workspace", [], None)
    return scope, list(allowed or []), reason


def _refresh_revisions(conn: Any, origin: str, thread_key: str) -> None:
    # Recompute both directions so capturing an older message repairs newer links.
    conn.execute(
        "UPDATE cmap.message_file f SET revision_of = ("
        "SELECT p.source_id FROM cmap.message_file p "
        "JOIN cmap.intake_item prior ON prior.origin = p.origin AND prior.external_id = p.message_ref "
        "JOIN cmap.source s ON s.id = p.source_id AND s.retracted_at IS NULL "
        "WHERE p.origin = f.origin AND p.thread_key = f.thread_key "
        "AND p.name_key = f.name_key AND p.sha256 <> f.sha256 AND p.status = 'ready' "
        "AND (prior.sent_at, prior.external_id) < (item.sent_at, item.external_id) "
        "ORDER BY prior.sent_at DESC, prior.external_id DESC, p.file_ref LIMIT 1) "
        "FROM cmap.intake_item item WHERE item.origin = f.origin "
        "AND item.external_id = f.message_ref AND f.origin = %s AND f.thread_key = %s "
        "AND f.status = 'ready'",
        (origin, thread_key),
    )


def store_file(
    conn: Any,
    origin: str,
    message_ref: str,
    thread_key: str,
    ref: FileRef,
    name: str,
    data: bytes,
) -> dict[str, Any]:
    """Inspect, screen and store one file. The caller commits."""
    insp = inspect_untrusted(name, data)
    if insp.gap:
        # Prohibited or unreadable bytes are never stored; only the gap is.
        withheld_name = "" if insp.gap == GAP_SECRET else name
        _record(
            conn,
            origin,
            message_ref,
            thread_key,
            ref,
            status="gap",
            gap=insp.gap,
            sha=None if insp.gap == GAP_SECRET else insp.sha256,
            name=withheld_name,
        )
        return {"status": "gap", "reason": insp.gap}
    from brain.read.detect import read_kind
    from brain.read.pipeline import read_chunks
    from brain.read.vision import local_image_reading

    with local_image_reading():
        try:
            chunks = read_chunks(read_kind(str(insp.kind), name), data)
        except (ValueError, RuntimeError):
            chunks = []
    if not chunks or secret_in_chunks([chunk.text for chunk in chunks]):
        reason = GAP_SECRET if chunks else GAP_UNREADABLE
        _record(conn, origin, message_ref, thread_key, ref, status="gap", gap=reason,
                name="" if chunks else name)
        return {"status": "gap", "reason": reason}
    sha = insp.sha256
    storage_path = f"{origin}/files/{sha}/{_safe_storage_name(name)}"
    exists = conn.execute(
        "SELECT storage_path, retracted_at FROM cmap.source WHERE sha256 = %s FOR UPDATE",
        (sha,),
    ).fetchone()
    if exists is not None:
        storage_path = exists[0]
    scope, allowed, qreason = _scope(conn, origin, thread_key)
    locator = {
        "surface": ref.surface,
        "message": message_ref,
        "thread_key": thread_key,
        "passages": len(chunks),
    }
    label = "Mail" if origin == "email" else "Teams"
    title_name = posixpath.basename(name.replace("\\", "/")) or "file"
    outcome, source_id = upsert_provider_source(
        conn,
        origin=origin,
        workspace_id=WORKSPACE,
        item_type=ITEM_TYPE,
        provider_id=f"{message_ref}:{ref.file_ref}:{sha}",
        provider_version=sha[:16],
        kind=str(insp.kind),
        title=f"{label} attachment: {title_name}"[:240],
        original_filename=title_name[:240],
        storage_path=storage_path,
        sha256=sha,
        size_bytes=len(data),
        map_eligible=scope == "workspace",
        visibility_scope=scope,
        allowed_employee_ids=allowed,
        quarantine_reason=qreason,
        parent_type="message",
        parent_id=message_ref,
        surface=ref.surface,
        locator=locator,
    )
    _record(
        conn,
        origin,
        message_ref,
        thread_key,
        ref,
        status="ready",
        sha=sha,
        source_id=source_id,
        name=name,
    )
    if exists is None or exists[1] is not None:
        storage_mod.get_storage().upload(storage_path, data, "application/octet-stream")
        if exists is not None:
            conn.execute(
                "UPDATE cmap.source SET read_state = 'queued', read_error = NULL WHERE id = %s::uuid",
                (source_id,),
            )
    return {"status": outcome, "source_id": source_id}


def withdraw_message_files(conn: Any, origin: str, message_ref: str) -> list[str]:
    """Drop one message's links to its files; retract a file with no live parent left.

    Called inside the caller's transaction whenever a message is withdrawn.
    Returns the retracted source ids.
    """
    from brain.intake.retract import retract_or_delete_source_data  # noqa: PLC0415

    conn.execute(
        "UPDATE cmap.message_file SET status = 'withdrawn', updated_at = now() "
        "WHERE origin = %s AND message_ref = %s",
        (origin, message_ref),
    )
    linked = conn.execute(
        "UPDATE cmap.source_parent_link SET retracted_at = now() "
        "WHERE origin = %s AND workspace_id = %s AND parent_type = 'message' "
        "AND parent_id = %s AND retracted_at IS NULL RETURNING source_id::text",
        (origin, WORKSPACE, message_ref),
    ).fetchall()
    orphaned = [
        sid
        for (sid,) in {tuple(r) for r in linked}
        if conn.execute(
            "SELECT 1 FROM cmap.source_parent_link WHERE source_id = %s::uuid "
            "AND retracted_at IS NULL LIMIT 1",
            (sid,),
        ).fetchone()
        is None
    ]
    if orphaned:
        retract_or_delete_source_data(conn, orphaned)
    for (thread_key,) in conn.execute(
        "SELECT DISTINCT thread_key FROM cmap.message_file WHERE origin = %s AND message_ref = %s",
        (origin, message_ref),
    ).fetchall():
        _refresh_revisions(conn, origin, thread_key)
    return orphaned


def withhold_secret_file(conn: Any, source_id: str, *, reason: str = GAP_SECRET) -> None:
    """A credential found only when the file was read: remove the file, keep the gap."""
    from brain.intake.reopen import reopen_on_change
    from brain.intake.retract import (
        lock_intake_source_changes,
        retract_or_delete_source_data,
    )

    lock_intake_source_changes(conn)
    threads = set(conn.execute(
        "UPDATE cmap.message_file SET status = 'gap', gap_reason = %s, name_key = NULL, "
        "sha256 = NULL, source_id = NULL, revision_of = NULL, updated_at = now() "
        "WHERE source_id = %s::uuid AND status <> 'withdrawn' RETURNING origin, thread_key",
        (reason, source_id),
    ).fetchall())
    for origin, thread_key in threads:
        _refresh_revisions(conn, origin, thread_key)
        reopen_on_change(conn, origin, thread_key, recovered_body=True)
    for path in retract_or_delete_source_data(conn, [source_id], hard_delete=True):
        try:
            storage_mod.get_storage().delete(path)
        except Exception:  # noqa: BLE001 - logged; the row is already gone
            logger.warning("message_files: stored secret file delete deferred")


# ---------------------------------------------------------------- sweep

_PENDING_SQL = """
SELECT i.id::text, i.origin, i.external_id, i.thread_key, i.raw
FROM cmap.intake_item i
WHERE i.origin IN ('email', 'teams_chat') AND i.retracted_at IS NULL
  AND i.files_scanned_at IS NULL AND i.drop_reason IS DISTINCT FROM 'secret'
  AND NOT i.restricted_review
  AND ((i.origin = 'email' AND EXISTS (SELECT 1 FROM cmap.mail_occurrence o
        WHERE o.intake_item_id = i.id AND o.removed_at IS NULL))
    OR (i.origin = 'teams_chat' AND (
          jsonb_array_length(COALESCE(i.raw->'attachments', '[]'::jsonb)) > 0
          OR COALESCE(i.raw->'body'->>'content', '') LIKE '%%/hostedContents/%%'
          OR EXISTS (SELECT 1 FROM cmap.message_file f
            WHERE f.origin = i.origin AND f.message_ref = i.external_id))))
ORDER BY i.sent_at DESC NULLS LAST
LIMIT %s
"""


def _mail_copies(conn: Any, item_id: str) -> list[tuple[str, str]]:
    return conn.execute(
        "SELECT o.mailbox, o.provider_id FROM cmap.mail_occurrence o "
        "LEFT JOIN cmap.mailbox_freshness f USING (tenant_id, mailbox) "
        "WHERE o.intake_item_id = %s::uuid AND o.removed_at IS NULL "
        "AND COALESCE(f.state, 'fresh') <> 'denied' ORDER BY o.last_verified_at DESC",
        (item_id,),
    ).fetchall()


def _mail_file_lists(
    client: httpx.Client, copies: list[tuple[str, str]]
) -> Iterator[list[FileRef]]:
    error = None
    accessible = False
    for mailbox, provider_id in copies:
        try:
            refs = mail_files(client, mailbox, provider_id)
        except (PermissionError, httpx.HTTPError, GraphPagingError, ValueError) as exc:
            if error is None or isinstance(error, PermissionError):
                error = exc
            continue
        accessible = True
        yield refs
    if not accessible:
        raise error or PermissionError(0)


def _prune_file_links(conn: Any, origin: str, message_ref: str) -> None:
    from brain.intake.retract import retract_or_delete_source_data

    links = conn.execute(
        "UPDATE cmap.source_parent_link l SET retracted_at = now() "
        "WHERE l.origin = %s AND l.workspace_id = %s AND l.parent_type = 'message' "
        "AND l.parent_id = %s AND l.retracted_at IS NULL AND NOT EXISTS ("
        "SELECT 1 FROM cmap.message_file f WHERE f.origin = l.origin "
        "AND f.message_ref = l.parent_id AND f.surface = l.surface "
        "AND f.source_id = l.source_id AND f.status = 'ready') RETURNING l.source_id::text",
        (origin, WORKSPACE, message_ref),
    ).fetchall()
    if links:
        orphaned = conn.execute(
            "SELECT id::text FROM cmap.source s WHERE s.id = ANY(%s::uuid[]) AND NOT EXISTS ("
            "SELECT 1 FROM cmap.source_parent_link l WHERE l.source_id = s.id AND l.retracted_at IS NULL)",
            ([sid for (sid,) in links],),
        ).fetchall()
        retract_or_delete_source_data(conn, [sid for (sid,) in orphaned])


def capture_message(conn: Any, client: httpx.Client, row: tuple) -> dict[str, int]:
    """Capture every file on one message. The caller commits."""
    from brain.intake.retract import lock_intake_source_changes

    item_id = row[0]
    counts = {"ready": 0, "gap": 0, "retry": 0}
    lock_intake_source_changes(conn)
    current = conn.execute(
        "SELECT origin, external_id, thread_key, raw FROM cmap.intake_item "
        "WHERE id = %s::uuid AND retracted_at IS NULL AND files_scanned_at IS NULL "
        "AND drop_reason IS DISTINCT FROM 'secret' AND NOT restricted_review FOR UPDATE",
        (item_id,),
    ).fetchone()
    if current is None:
        return counts
    origin, message_ref, thread_key, raw = current
    whole = FileRef("*", "message", "")
    alternates = iter(())
    cached_alternates: list[list[FileRef]] = []
    listed = False
    try:
        if origin == "email":
            alternates = _mail_file_lists(client, _mail_copies(conn, item_id))
            refs = next(alternates)
            while not refs:
                later = next(alternates, None)
                if later is None:
                    break
                refs = later
        else:
            refs = teams_files(raw or {})
        listed = True
    except PermissionError:
        _record(
            conn, origin, message_ref, thread_key, whole, status="gap", gap=GAP_DENIED
        )
        refs, counts["gap"] = [], 1
    except (GraphPagingError, httpx.HTTPError, ValueError):
        if (
            _record(
                conn,
                origin,
                message_ref,
                thread_key,
                whole,
                status="gap",
                gap=GAP_FETCH,
            )
            < MAX_ATTEMPTS
        ):
            counts["retry"] = 1
            return counts
        refs, counts["gap"] = [], 1

    def fetch(ref: FileRef) -> tuple[str, bytes]:
        try:
            if ref.gap == GAP_DENIED:
                raise PermissionError(0)
            return fetch_bytes(client, ref)
        except PermissionError as denied:
            if origin != "email":
                raise
            key = (ref.name, ref.surface)
            unique_name = sum((original.name, original.surface) == key for original in refs) == 1
            for alternatives in chain(cached_alternates[:], alternates):
                if alternatives not in cached_alternates:
                    cached_alternates.append(alternatives)
                matches = [alt for alt in alternatives if (alt.name, alt.surface) == key]
                match = next((alt for alt in matches if alt.file_ref == ref.file_ref), None)
                if match is None and unique_name and len(matches) == 1:
                    match = matches[0]
                if match is None or match.gap:
                    continue
                try:
                    return fetch_bytes(client, match)
                except PermissionError:
                    continue
            raise denied

    for ref in refs:
        if ref.gap and ref.gap != GAP_DENIED:
            _record(
                conn, origin, message_ref, thread_key, ref, status="gap", gap=ref.gap
            )
            counts["gap"] += 1
            continue
        try:
            name, data = fetch(ref)
        except PermissionError:
            _record(
                conn, origin, message_ref, thread_key, ref, status="gap", gap=GAP_DENIED
            )
            counts["gap"] += 1
            continue
        except OverflowError:
            _record(
                conn,
                origin,
                message_ref,
                thread_key,
                ref,
                status="gap",
                gap=GAP_OVERSIZED,
            )
            counts["gap"] += 1
            continue
        except httpx.HTTPError:
            if (
                _record(
                    conn,
                    origin,
                    message_ref,
                    thread_key,
                    ref,
                    status="gap",
                    gap=GAP_FETCH,
                )
                < MAX_ATTEMPTS
            ):
                counts["retry"] += 1
            else:
                counts["gap"] += 1
            continue
        out = store_file(conn, origin, message_ref, thread_key, ref, name, data)
        counts["ready" if out["status"] != "gap" else "gap"] += 1
    removed = 0
    if listed and not counts["retry"]:
        removed = conn.execute(
            "UPDATE cmap.message_file SET status = 'withdrawn', updated_at = now() "
            "WHERE origin = %s AND message_ref = %s AND status <> 'withdrawn' "
            "AND NOT (file_ref = ANY(%s))",
            (origin, message_ref, [ref.file_ref for ref in refs]),
        ).rowcount
    _prune_file_links(conn, origin, message_ref)
    if listed:
        _refresh_revisions(conn, origin, thread_key)
    if not counts["retry"]:
        conn.execute(
            "UPDATE cmap.intake_item SET files_scanned_at = now() WHERE id = %s::uuid",
            (item_id,),
        )
    if counts["ready"] or counts["gap"] or removed:
        from brain.intake.reopen import reopen_on_change  # noqa: PLC0415

        with conn.cursor() as cur:
            reopen_on_change(cur, origin, thread_key, recovered_body=True)
    return counts


def sweep(conn: Any, client: httpx.Client, *, limit: int = 200) -> dict[str, int]:
    """Capture files on up to ``limit`` collected messages; one commit per message."""
    report = {"messages": 0, "ready": 0, "gap": 0, "retry": 0, "failed": 0}
    conn.execute("SET LOCAL statement_timeout = '5min'")  # ends at the commit below
    rows = conn.execute(_PENDING_SQL, (limit,)).fetchall()
    conn.commit()
    for row in rows:
        try:
            counts = capture_message(conn, client, row)
            conn.commit()
        except Exception as exc:  # noqa: BLE001 - one message never stops the rest
            conn.rollback()
            logger.warning("message_files: capture failed (%s)", type(exc).__name__)
            report["failed"] += 1
            continue
        report["messages"] += 1
        for k, v in counts.items():
            report[k] += v
    return report


def mark_mail_with_files(
    conn: Any, client: httpx.Client, mailbox: str, since: str
) -> int:
    """Recovery: flag collected messages Graph says carry files (rows stored before B3).

    Pages ids only; the sweep then captures them. The caller commits.
    """
    url = (
        f"{GRAPH}/users/{quote(mailbox)}/messages?$select=id"
        f"&$filter=hasAttachments eq true and receivedDateTime ge {since}&$top=500"
    )
    flagged = 0
    batch: list[str] = []

    def flush() -> int:
        if not batch:
            return 0
        n = conn.execute(
            "UPDATE cmap.intake_item i SET raw = jsonb_set(COALESCE(i.raw, '{}'::jsonb), "
            "'{hasAttachments}', 'true'::jsonb) FROM cmap.mail_occurrence o "
            "WHERE o.intake_item_id = i.id AND o.mailbox = %s AND o.provider_id = ANY(%s) "
            "AND i.files_scanned_at IS NULL "
            "AND COALESCE(i.raw->>'hasAttachments', 'false') <> 'true'",
            (mailbox, list(batch)),
        ).rowcount
        batch.clear()
        return n

    for m in graph_pages(client, url):
        if m.get("id"):
            batch.append(str(m["id"]))
        if len(batch) >= 500:
            flagged += flush()
    flagged += flush()
    return flagged


def secret_in_chunks(texts: list[str]) -> bool:
    return any(contains_secret(t, None) for t in texts)


__all__ = [
    "FileRef",
    "Inspection",
    "capture_message",
    "inspect_untrusted",
    "mark_mail_with_files",
    "store_file",
    "sweep",
    "withdraw_message_files",
    "withhold_secret_file",
]
