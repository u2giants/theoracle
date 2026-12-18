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
import html
import io
import logging
import posixpath
import re
import zipfile
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, unquote, urlparse

import httpx

from brain import storage as storage_mod
from brain.db import MAIN_LANE, insert_job
from brain.graph_ms import GRAPH
from brain.intake.screen import contains_secret
from brain.read.detect import (
    KIND_DOCX,
    KIND_IMAGE,
    KIND_PDF,
    KIND_PPTX,
    KIND_TEXT,
    KIND_XLSX,
    MAX_ARCHIVE_MEMBERS,
    MAX_ARCHIVE_RATIO,
    MAX_ARCHIVE_UNCOMPRESSED_BYTES,
    MAX_OFFICE_UNCOMPRESSED_BYTES,
    DetectError,
    check_image_bounds,
    detect_kind,
)
from brain.visibility import upsert_provider_source

logger = logging.getLogger(__name__)

ORIGINS = ("email", "teams_chat")
WORKSPACE = "graph"
ITEM_TYPE = "attachment"
MAX_FILE_BYTES = 45 * 1024 * 1024
MAX_PROBE_CHARS = 4 * 1024 * 1024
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
_XML_TAG = re.compile(rb"<[^>]+>")
_HOSTED_SRC = re.compile(
    r'src="(https://graph\.microsoft\.com/v1\.0/[^"]+/hostedContents/[^"]+/\$value)"'
)
_SHAREPOINT_HOST = re.compile(r"(?i)^[a-z0-9-]+(?:-my)?\.sharepoint\.com$")
_BODY_URL = re.compile(r"""https://[A-Za-z0-9-]+\.sharepoint\.com/[^\s"'<>]+""")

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
GAP_NOT_FILE = "link_not_a_file"
GAP_SHORT_LINK = (
    "short_link"  # sharing link with no path; read-only app access cannot open it
)
GAP_NOT_RELEVANT = "not_relevant"  # stored as "not_relevant:<reason>"
GAP_UNJUDGED = "relevance_unchecked"  # retried like fetch_failed


@dataclass
class Inspection:
    sha256: str
    kind: str | None = None
    gap: str | None = None
    flags: dict[str, Any] = field(default_factory=dict)


@dataclass
class FileRef:
    """One file named on a message; ``url`` is always a Graph URL or a SharePoint web URL."""

    file_ref: str
    surface: str  # attachment | inline | reference | hosted | link
    name: str
    url: str | None = None
    gap: str | None = None
    metadata: dict[str, Any] | None = field(default=None, repr=False)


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
    size = 0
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
        if size < MAX_PROBE_CHARS:
            text = (
                _XML_TAG.sub(b" ", body)
                if name.endswith(".xml") or outer_is_archive
                else b""
            )
            chunk = text.decode("utf-8", "ignore")
            parts.append(chunk)
            size += len(chunk)
        parts.append(name)
    return None, "\n".join(parts)


def _pdf_probe(data: bytes) -> tuple[str | None, str]:
    if b"/Encrypt" in data:
        return GAP_ENCRYPTED, ""
    import pypdfium2 as pdfium  # noqa: PLC0415

    from brain.read.pdfium_lock import pdfium_lock  # noqa: PLC0415

    with pdfium_lock:
        doc = None
        try:
            doc = pdfium.PdfDocument(data)
            out: list[str] = []
            for idx in range(min(len(doc), MAX_PDF_PROBE_PAGES)):
                page = doc[idx]
                try:
                    tp = page.get_textpage()
                    try:
                        out.append(tp.get_text_bounded())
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
    Images cannot be screened before optical reading; the reader screens them.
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
    if kind in (KIND_DOCX, KIND_XLSX, KIND_PPTX) or ext == ".zip":
        gap, probe = _zip_gap(data, outer_is_archive=ext == ".zip")
        if gap:
            insp.gap = gap
            return insp
    elif kind == KIND_PDF:
        gap, probe = _pdf_probe(data)
        if gap:
            insp.gap = gap
            return insp
        if b"/JavaScript" in data or b"/Launch" in data:
            insp.flags["active_content_disabled"] = True
    elif kind == KIND_IMAGE:
        try:
            check_image_bounds(data, allow_oversized_edge=True)
        except DetectError:
            insp.gap = GAP_OVERSIZED_IMAGE
            return insp
        insp.flags["screen_after_read"] = True
    elif kind == KIND_TEXT:
        probe = data[:MAX_PROBE_CHARS].decode("utf-8", "ignore")
    if probe and contains_secret(probe, None):
        insp.gap = GAP_SECRET
        return insp
    insp.kind = kind
    return insp


# ---------------------------------------------------------------- Graph reads


def _stream(
    client: httpx.Client,
    url: str,
    *,
    auth: bool = True,
    cap: int = MAX_FILE_BYTES,
    follow: bool = False,
) -> bytes:
    req = client.build_request("GET", url)
    if not auth:
        req.headers.pop("Authorization", None)
    resp = client.send(req, stream=True)
    if follow and resp.status_code in (301, 302, 303, 307, 308):
        # Graph /content redirects to a pre-signed tenant URL: follow it once,
        # without the Graph token, and only to the tenant's own hosts.
        target = resp.headers.get("location") or ""
        resp.close()
        if not is_tenant_file_url(target):
            raise PermissionError(0)
        return _stream(client, target, auth=False, cap=cap)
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


def _fetch_shared(client: httpx.Client, ref: FileRef, cap: int) -> tuple[str, bytes]:
    """Read a tenant SharePoint/OneDrive file through Graph; never the web URL itself."""
    body = ref.metadata or shared_meta(client, str(ref.url), cap)
    name = str(body.get("name") or "")
    dl = body.get("@microsoft.graph.downloadUrl")
    if dl and is_tenant_file_url(dl):
        return name, _stream(client, dl, auth=False, cap=cap)
    # Graph often omits the pre-signed download URL (e.g. under $select or for
    # sharing links); read the bytes through the item's Graph content endpoint.
    drive = str((body.get("parentReference") or {}).get("driveId") or "")
    item = str(body.get("id") or "")
    if not drive or not item:
        raise PermissionError(0)
    content = (
        f"{GRAPH}/drives/{quote(drive, safe='')}/items/{quote(item, safe='')}/content"
    )
    return name, _stream(client, content, cap=cap, follow=True)


class NotAFileError(Exception):
    """A shared link points at a folder or page, not a file."""


class ShortLinkError(PermissionError):
    """A short sharing link with no path that read-only app access cannot open."""


_SITE_ROOT = re.compile(r"^/(sites|teams|personal)/([^/]+)(/.*)?$", re.IGNORECASE)


def _path_item_url(client: httpx.Client, url: str) -> str | None:
    """Graph item URL for a path-style SharePoint/OneDrive link, else None."""
    parsed = urlparse(url)
    path = re.sub(r"^/:[a-z]:/r/", "/", unquote(parsed.path), flags=re.IGNORECASE)
    m = _SITE_ROOT.match(path)
    if not m or not m.group(3) or m.group(3).startswith("/_layouts/"):
        return None
    host = parsed.hostname or ""
    site_path = f"/{m.group(1)}/{m.group(2)}"
    site = client.get(
        f"{GRAPH}/sites/{host}:{quote(site_path)}", params={"$select": "id"}
    )
    if site.status_code in (401, 403, 404, 410):
        raise PermissionError(site.status_code)
    site.raise_for_status()
    drives = client.get(
        f"{GRAPH}/sites/{site.json()['id']}/drives", params={"$select": "id,webUrl"}
    )
    if drives.status_code in (401, 403, 404, 410):
        raise PermissionError(drives.status_code)
    drives.raise_for_status()
    full = f"https://{host}{path}".rstrip("/")
    folded = (full + "/").casefold()
    best: tuple[int, str, str] | None = None
    for d in drives.json().get("value") or []:
        web = unquote(str(d.get("webUrl") or "")).rstrip("/")
        if web and folded.startswith(web.casefold() + "/"):
            if best is None or len(web) > best[0]:
                best = (len(web), str(d["id"]), full[len(web) + 1 :])
    if best is None or not best[2]:
        return None
    return f"{GRAPH}/drives/{best[1]}/root:/{quote(best[2])}"


def shared_meta(
    client: httpx.Client, url: str, cap: int = MAX_FILE_BYTES
) -> dict[str, Any]:
    """Graph metadata for a tenant file link (read-only; no bytes).

    App-only ``Files.Read.All`` cannot redeem ``/shares`` links, so a link that
    names its site and file path is opened by that path instead. Short sharing
    links (``/:x:/s/...``, ``Doc.aspx?sourcedoc=``) carry no path: they still
    try ``/shares`` and, when refused, become a ``short_link`` gap.
    """
    select = {"$select": "id,name,size,file,folder,parentReference"}
    located = _path_item_url(client, url)
    if located:
        meta = client.get(located, params=select)
        if meta.status_code in (401, 403, 404, 410):
            raise PermissionError(meta.status_code)
    else:
        meta = client.get(f"{GRAPH}/shares/{_share_id(url)}/driveItem", params=select)
        if meta.status_code in (401, 403, 404, 410):
            raise ShortLinkError(meta.status_code)
    meta.raise_for_status()
    body = meta.json()
    if body.get("folder") is not None:
        raise NotAFileError
    if int(body.get("size") or 0) > cap:
        raise OverflowError
    return body


def mail_files(client: httpx.Client, mailbox: str, message_id: str) -> list[FileRef]:
    base = f"{GRAPH}/users/{quote(mailbox)}/messages/{quote(message_id, safe='')}/attachments"
    resp = client.get(base, params={"$select": "id,name,contentType,size,isInline"})
    if resp.status_code in (401, 403, 404, 410):
        raise PermissionError(resp.status_code)
    resp.raise_for_status()
    out: list[FileRef] = []
    for att in resp.json().get("value") or []:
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
            src = full.json().get("sourceUrl") if full.status_code == 200 else None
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
    seen = {r.url for r in out}
    for url in body_links(raw):
        if url in seen:
            continue  # the same file is already a reference attachment
        seen.add(url)
        out.append(
            FileRef(
                "link:" + hashlib.sha256(url.encode()).hexdigest()[:32],
                "link",
                link_name(url),
                url,
            )
        )
    for src in _HOSTED_SRC.findall(((raw.get("body") or {}).get("content")) or ""):
        hid = src.rsplit("/hostedContents/", 1)[1].split("/", 1)[0]
        out.append(FileRef(f"hosted:{hid}", "hosted", "", src))
    return out


def body_links(raw: dict[str, Any]) -> list[str]:
    """Tenant SharePoint/OneDrive URLs pasted into a Teams message body (#768, Dec 14)."""
    content = html.unescape(((raw.get("body") or {}).get("content")) or "")
    out: list[str] = []
    for url in _BODY_URL.findall(content):
        url = url.rstrip(".,;:)]}")
        if "/hostedContents/" in url:
            continue
        if is_tenant_file_url(url) and url not in out:
            out.append(url)
    return out[:10]


def link_name(url: str) -> str:
    """Best-effort file name from a link; sharing links are often opaque."""
    base = posixpath.basename(unquote(urlparse(url).path).rstrip("/"))
    return base if _ext(base) else ""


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
    if ref.surface in ("reference", "link"):
        name, data = _fetch_shared(client, ref, cap)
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
    revision_of: str | None = None,
    name: str | None = None,
) -> int:
    row = conn.execute(
        "INSERT INTO cmap.message_file (origin, message_ref, thread_key, file_ref, surface, "
        "name_key, sha256, status, gap_reason, source_id, revision_of) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::uuid, %s::uuid) "
        "ON CONFLICT (origin, message_ref, file_ref) DO UPDATE SET "
        "surface = EXCLUDED.surface, name_key = EXCLUDED.name_key, "
        "sha256 = EXCLUDED.sha256, status = EXCLUDED.status, gap_reason = EXCLUDED.gap_reason, "
        "source_id = EXCLUDED.source_id, revision_of = COALESCE(EXCLUDED.revision_of, "
        "cmap.message_file.revision_of), attempts = cmap.message_file.attempts + 1, "
        "updated_at = now() WHERE cmap.message_file.status <> 'withdrawn' "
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
            revision_of,
        ),
    ).fetchone()
    return int(row[0]) if row else MAX_ATTEMPTS


def _scope(
    conn: Any, origin: str, thread_key: str
) -> tuple[str, list[str], str | None]:
    parent = conn.execute(
        "SELECT s.quarantine_reason FROM cmap.intake_thread t "
        "JOIN cmap.source s ON s.id = t.source_id "
        "WHERE t.origin = %s AND t.thread_key = %s "
        "AND s.visibility_scope = 'quarantined' LIMIT 1",
        (origin, thread_key),
    ).fetchone()
    if parent is not None:
        return "quarantined", [], parent[0] or "parent_thread_quarantined"
    if origin != "email":
        return "workspace", [], None
    from brain.intake.ingest import email_visibility  # noqa: PLC0415

    scope, allowed, reason = email_visibility(conn, thread_key, "workspace", [], None)
    return scope, list(allowed or []), reason


def _other_live_unquarantined_carrier(
    conn: Any, sha: str, origin: str, thread_key: str
) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM cmap.source s "
            "JOIN cmap.source_parent_link l ON l.source_id = s.id "
            "  AND l.parent_type = 'message' AND l.retracted_at IS NULL "
            "JOIN cmap.intake_item i ON i.origin = l.origin "
            "  AND i.external_id = l.parent_id AND i.retracted_at IS NULL "
            "LEFT JOIN cmap.intake_thread t ON t.origin = i.origin "
            "  AND t.thread_key = i.thread_key "
            "LEFT JOIN cmap.source ts ON ts.id = t.source_id "
            "WHERE s.sha256 = %s AND s.retracted_at IS NULL "
            "  AND s.visibility_scope <> 'quarantined' "
            "  AND NOT (i.origin = %s AND i.thread_key = %s) "
            "  AND (ts.id IS NULL OR (ts.retracted_at IS NULL AND ts.visibility_scope <> 'quarantined')) "
            "  AND (i.origin <> 'email' OR NOT EXISTS ("
            "    SELECT 1 FROM cmap.mail_occurrence mo WHERE mo.intake_item_id = i.id"
            "  ) OR EXISTS ("
            "    SELECT 1 FROM cmap.mail_occurrence mo "
            "    LEFT JOIN cmap.mailbox_freshness mf ON mf.tenant_id = mo.tenant_id AND mf.mailbox = mo.mailbox "
            "    WHERE mo.intake_item_id = i.id AND mo.removed_at IS NULL "
            "      AND COALESCE(mf.state, 'fresh') <> 'denied'"
            "  )) LIMIT 1",
            (sha, origin, thread_key),
        ).fetchone()
    )


def _previous_revision(
    conn: Any, origin: str, thread_key: str, message_ref: str, key: str | None, sha: str
) -> str | None:
    if not key:
        return None
    row = conn.execute(
        "SELECT f.source_id::text FROM cmap.message_file f "
        "JOIN cmap.source s ON s.id = f.source_id AND s.retracted_at IS NULL "
        "WHERE f.origin = %s AND f.thread_key = %s AND f.name_key = %s "
        "AND f.status = 'ready' AND f.sha256 <> %s AND f.message_ref <> %s "
        "ORDER BY f.first_seen_at DESC LIMIT 1",
        (origin, thread_key, key, sha, message_ref),
    ).fetchone()
    return row[0] if row else None


def store_file(
    conn: Any,
    origin: str,
    message_ref: str,
    thread_key: str,
    ref: FileRef,
    name: str,
    data: bytes,
    *,
    enqueue_reads: bool = True,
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
    sha = insp.sha256
    key = name_key(name)
    revision_of = _previous_revision(conn, origin, thread_key, message_ref, key, sha)
    storage_path = f"{origin}/files/{sha}/{_safe_storage_name(name)}"
    exists = conn.execute(
        "SELECT 1 FROM cmap.source WHERE sha256 = %s AND storage_path = %s "
        "AND retracted_at IS NULL LIMIT 1",
        (sha, storage_path),
    ).fetchone()
    if exists is None:
        storage_mod.get_storage().upload(storage_path, data, "application/octet-stream")
    scope, allowed, qreason = _scope(conn, origin, thread_key)
    if scope == "quarantined" and _other_live_unquarantined_carrier(
        conn, sha, origin, thread_key
    ):
        # Consistent with retract.quarantine_or_revoke_source (#1660): a file
        # stays usable while another live, unquarantined message carries it.
        scope, allowed, qreason = "workspace", [], None
    locator = {
        "surface": ref.surface,
        "message": message_ref,
        "thread_key": thread_key,
        **({"revision_of": revision_of} if revision_of else {}),
        **insp.flags,
    }
    label = "Mail" if origin == "email" else "Teams"
    title_name = posixpath.basename(name.replace("\\", "/")) or "file"
    outcome, source_id = upsert_provider_source(
        conn,
        origin=origin,
        workspace_id=WORKSPACE,
        item_type=ITEM_TYPE,
        provider_id=f"{message_ref}:{ref.file_ref}",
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
    unquarantined = False
    if scope == "workspace" and outcome == "linked_existing":
        # A live, unquarantined carrier lifts a quarantine placed when only a
        # quarantined thread held the file (#1660 order-independence).
        row = conn.execute(
            "UPDATE cmap.source SET visibility_scope = 'workspace', "
            "quarantine_reason = NULL, map_eligible = true "
            "WHERE id = %s::uuid AND retracted_at IS NULL "
            "AND visibility_scope = 'quarantined' "
            "AND origin IN ('email', 'teams_chat') AND provider_item_type = %s "
            "RETURNING read_state",
            (source_id, ITEM_TYPE),
        ).fetchone()
        unquarantined = bool(row and row[0] == "queued")
    _record(
        conn,
        origin,
        message_ref,
        thread_key,
        ref,
        status="ready",
        sha=sha,
        source_id=source_id,
        revision_of=revision_of,
        name=name,
    )
    if enqueue_reads and scope != "quarantined" and (outcome == "created" or unquarantined):
        insert_job(conn, "read_source", {"source_id": source_id}, lane=MAIN_LANE)
    return {"status": outcome, "source_id": source_id, "revision_of": revision_of}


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
    return orphaned


def withhold_secret_file(conn: Any, source_id: str) -> None:
    """A credential found only when the file was read: remove the file, keep the gap."""
    from brain.intake.retract import retract_or_delete_source_data  # noqa: PLC0415

    conn.execute(
        "UPDATE cmap.message_file SET status = 'gap', gap_reason = %s, name_key = NULL, "
        "sha256 = NULL, source_id = NULL, updated_at = now() WHERE source_id = %s::uuid",
        (GAP_SECRET, source_id),
    )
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
  AND ((i.origin = 'email' AND COALESCE(i.raw->>'hasAttachments', 'false') = 'true')
    OR (i.origin = 'teams_chat' AND (
          jsonb_array_length(COALESCE(i.raw->'attachments', '[]'::jsonb)) > 0
          OR COALESCE(i.raw->'body'->>'content', '') LIKE '%%/hostedContents/%%'
          OR COALESCE(i.raw->'body'->>'content', '') LIKE '%%.sharepoint.com/%%')))
ORDER BY i.sent_at DESC NULLS LAST
LIMIT %s
"""


def _mail_copy(conn: Any, item_id: str) -> tuple[str, str] | None:
    return conn.execute(
        "SELECT mailbox, provider_id FROM cmap.mail_occurrence "
        "WHERE intake_item_id = %s::uuid AND removed_at IS NULL "
        "ORDER BY last_verified_at DESC LIMIT 1",
        (item_id,),
    ).fetchone()


def capture_message(
    conn: Any, client: httpx.Client, row: tuple, *, judge: Any = None
) -> dict[str, int]:
    """Capture every file on one message. The caller commits.

    Links pasted into a Teams message are read only when ``judge`` (default:
    the cheap relevance gate in ``teams_links``) says the chat makes the file
    look like company business; otherwise the skip and its reason are recorded.
    """
    item_id, origin, message_ref, thread_key, raw = row
    counts = {"ready": 0, "gap": 0, "retry": 0, "skipped": 0}
    whole = FileRef("*", "message", "")
    try:
        if origin == "email":
            copy = _mail_copy(conn, item_id)
            if copy is None:
                refs = []
            else:
                refs = mail_files(client, copy[0], copy[1])
        else:
            refs = teams_files(raw or {})
    except PermissionError:
        _record(
            conn, origin, message_ref, thread_key, whole, status="gap", gap=GAP_DENIED
        )
        refs, counts["gap"] = [], 1
    except (httpx.HTTPError, ValueError):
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
        refs = []
    for ref in refs:
        if ref.gap:
            _record(
                conn, origin, message_ref, thread_key, ref, status="gap", gap=ref.gap
            )
            counts["gap"] += 1
            continue
        try:
            if ref.surface == "link":
                skip = _judge_link(conn, client, ref, raw, item_id, thread_key, judge)
                if skip == GAP_UNJUDGED:
                    attempts = _record(
                        conn,
                        origin,
                        message_ref,
                        thread_key,
                        ref,
                        status="gap",
                        gap=GAP_UNJUDGED,
                    )
                    counts["retry" if attempts < MAX_ATTEMPTS else "gap"] += 1
                    continue
                if skip:
                    _record(
                        conn,
                        origin,
                        message_ref,
                        thread_key,
                        ref,
                        status="gap",
                        gap=skip,
                    )
                    counts["skipped"] += 1
                    continue
            name, data = fetch_bytes(client, ref)
        except ShortLinkError:
            _record(
                conn,
                origin,
                message_ref,
                thread_key,
                ref,
                status="gap",
                gap=GAP_SHORT_LINK,
            )
            counts["gap"] += 1
            continue
        except NotAFileError:
            _record(
                conn,
                origin,
                message_ref,
                thread_key,
                ref,
                status="gap",
                gap=GAP_NOT_FILE,
            )
            counts["gap"] += 1
            continue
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
    if not counts["retry"]:
        conn.execute(
            "UPDATE cmap.intake_item SET files_scanned_at = now() WHERE id = %s::uuid",
            (item_id,),
        )
    if counts["ready"] or counts["gap"] or counts["skipped"]:
        from brain.intake.reopen import reopen_on_change  # noqa: PLC0415

        with conn.cursor() as cur:
            reopen_on_change(cur, origin, thread_key)
    return counts


def _judge_link(
    conn: Any,
    client: httpx.Client,
    ref: FileRef,
    raw: dict[str, Any],
    item_id: str,
    thread_key: str,
    judge: Any,
) -> str | None:
    """Return ``None`` to read the link, a ``not_relevant:<reason>`` gap, or GAP_UNJUDGED."""
    from brain.intake import teams_links  # noqa: PLC0415

    # Screen the actual item and download that same item, even for named URLs.
    ref.metadata = shared_meta(client, str(ref.url))
    ref.name = str(ref.metadata.get("name") or "")
    if not ref.name:
        return GAP_UNJUDGED
    context = teams_links.chat_context(conn, item_id, thread_key, raw)
    verdict = (judge or teams_links.judge_relevance)(context, ref.name)
    if verdict is None:
        return GAP_UNJUDGED
    relevant, reason = verdict
    return None if relevant else f"{GAP_NOT_RELEVANT}:{reason}"[:80]


def _requeue_denied_teams_links(conn: Any) -> None:
    """Queue the old Graph download failures once, without clearing their gaps."""
    conn.execute(
        "WITH recovery AS ("
        "  UPDATE cmap.connector_state "
        "  SET cursor = cursor || '{\"teams_link_content_recovery\": true}'::jsonb "
        "  WHERE origin = 'teams_chat' AND NOT (cursor ? 'teams_link_content_recovery') "
        "  RETURNING origin"
        ") "
        "UPDATE cmap.intake_item i SET files_scanned_at = NULL FROM recovery "
        "WHERE i.origin = recovery.origin AND i.retracted_at IS NULL "
        "AND i.files_scanned_at IS NOT NULL AND i.drop_reason IS DISTINCT FROM 'secret' "
        "AND EXISTS (SELECT 1 FROM cmap.message_file f WHERE f.origin = i.origin "
        "AND f.message_ref = i.external_id AND f.surface = 'link' "
        "AND f.status = 'gap' AND f.gap_reason = %s)",
        (GAP_DENIED,),
    )


def _requeue_denied_teams_references(conn: Any) -> None:
    """Queue pre-#1766 Teams shared-file reference denials once, without clearing gaps."""
    conn.execute(
        "WITH recovery AS ("
        "  UPDATE cmap.connector_state "
        "  SET cursor = cursor || '{\"teams_reference_access_recovery\": true}'::jsonb "
        "  WHERE origin = 'teams_chat' AND NOT (cursor ? 'teams_reference_access_recovery') "
        "  RETURNING origin"
        ") "
        "UPDATE cmap.intake_item i SET files_scanned_at = NULL FROM recovery "
        "WHERE i.origin = recovery.origin AND i.retracted_at IS NULL "
        "AND i.files_scanned_at IS NOT NULL AND i.drop_reason IS DISTINCT FROM 'secret' "
        "AND EXISTS (SELECT 1 FROM cmap.message_file f WHERE f.origin = i.origin "
        "AND f.message_ref = i.external_id AND f.surface = 'reference' "
        "AND f.status = 'gap' AND f.gap_reason = %s)",
        (GAP_DENIED,),
    )


def sweep(conn: Any, client: httpx.Client, *, limit: int = 200) -> dict[str, int]:
    """Capture files on up to ``limit`` collected messages; one commit per message."""
    report = {
        "messages": 0,
        "ready": 0,
        "gap": 0,
        "retry": 0,
        "skipped": 0,
        "failed": 0,
    }
    conn.execute("SET LOCAL statement_timeout = '5min'")  # ends at the commit below
    _requeue_denied_teams_links(conn)
    _requeue_denied_teams_references(conn)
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
    from brain.graph_ms import graph_pages  # noqa: PLC0415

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


def mark_teams_links(conn: Any) -> int:
    """Requeue scanned messages with an unrecorded, non-attachment link."""
    rows = conn.execute(
        "SELECT i.id, i.raw, ARRAY(SELECT f.file_ref FROM cmap.message_file f "
        "WHERE f.origin = i.origin AND f.message_ref = i.external_id "
        "AND f.surface = 'link' AND f.status <> 'withdrawn') "
        "FROM cmap.intake_item i "
        "WHERE i.origin = 'teams_chat' AND i.retracted_at IS NULL "
        "AND i.files_scanned_at IS NOT NULL "
        "AND i.drop_reason IS DISTINCT FROM 'secret' "
        "AND COALESCE(i.raw->'body'->>'content', '') LIKE '%.sharepoint.com/%'"
    )
    missing = [
        item_id
        for item_id, raw, recorded in rows
        if any(
            ref.surface == "link" and ref.file_ref not in recorded
            for ref in teams_files(raw)
        )
    ]
    if not missing:
        return 0
    return conn.execute(
        "UPDATE cmap.intake_item SET files_scanned_at = NULL "
        "WHERE id = ANY(%s) AND files_scanned_at IS NOT NULL AND retracted_at IS NULL "
        "AND drop_reason IS DISTINCT FROM 'secret'",
        (missing,),
    ).rowcount


def secret_in_chunks(texts: list[str]) -> bool:
    return any(contains_secret(t, None) for t in texts)


__all__ = [
    "FileRef",
    "Inspection",
    "capture_message",
    "inspect_untrusted",
    "mark_mail_with_files",
    "mark_teams_links",
    "store_file",
    "sweep",
    "withdraw_message_files",
    "withhold_secret_file",
]
