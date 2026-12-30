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
  read through Graph under the collector's existing authorization, and only
  when Microsoft shows the sender (or the whole company) may open them (#2080).
- An email's files are read only when the email's own text passes the check in
  ``email_files`` (#2047, owner ruling Q66).
- Identical bytes are stored once; every message carrying them is a separate
  parent link. A file stays usable only while at least one parent message is
  live, so withdrawing the original never hides a forwarded copy and
  withdrawing every copy retracts the file.
- A later file with the same name in the same conversation and different bytes
  is linked to the earlier one as its revision, by send time.
- Each file commits on its own under the intake lock, after checking that its
  message is still live, so a withdrawal during a download always wins.

Users never see these files; only Brain answers use them.
"""

from __future__ import annotations

import base64
import hashlib
import html
import io
import json
import logging
import posixpath
import re
import time
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from typing import Any
from urllib.parse import quote, unquote, urlparse

import httpx

from brain import storage as storage_mod
from brain.config import get_settings
from brain.db import MAIN_LANE, insert_job
from brain.graph_ms import GRAPH, GraphPagingError, get_retry, graph_pages
from brain.intake import email_files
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
MAX_ATTEMPTS = 3
CHARS_PER_PASSAGE = 3000  # rough, for the spend estimate only
_DENIED = (401, 403, 404, 410)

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
# Office splits one word across runs; only these end a line of visible text.
_XML_BREAK = re.compile(rb"</(?:\w+:)?(?:p|si|c|row|tc)>")
_HOSTED_SRC = re.compile(
    r'src="(https://graph\.microsoft\.com/v1\.0/[^"]+/hostedContents/[^"]+/\$value)"'
)
_SHAREPOINT_HOST = re.compile(r"(?i)^[a-z0-9-]+(?:-my)?\.sharepoint\.com$")
_BODY_URL = re.compile(r"""https://[A-Za-z0-9-]+\.sharepoint\.com/[^\s"'<>]+""")

# Gap reasons. ``fetch_failed`` is the only one retried.
GAP_SECRET = "secret"
GAP_PRIVATE = "private_paper"  # stored as "private_paper:<kind>"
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
GAP_NOT_SHARED = "sender_access_not_proven"  # Oracle could open it; the sender may not


@dataclass
class Inspection:
    sha256: str
    kind: str | None = None
    gap: str | None = None
    flags: dict[str, Any] = field(default_factory=dict)
    passages: int = 1  # estimated, for the spend cap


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
        try:
            with zf.open(info) as fh:
                body = fh.read(info.file_size + 1)
        except (zipfile.BadZipFile, zlib.error, EOFError, OSError, RuntimeError, ValueError):
            return GAP_UNREADABLE, ""  # corrupt member or unsupported compression
        if outer_is_archive and (ext in _ARCHIVE_EXT or body[:4] == b"PK\x03\x04"):
            # Office files inside an archive are zips too: one level only.
            return GAP_NESTED, ""
        if outer_is_archive and ext != ".xml":
            # Screen the member as its own file (a PDF's text is not in its bytes).
            if inspect_untrusted(name, body).gap == GAP_SECRET:
                return GAP_SECRET, ""
        if ext == ".xml" or outer_is_archive:
            parts.append(_XML_TAG.sub(b" ", body).decode("utf-8", "ignore"))
        if ext == ".xml":
            joined = _XML_TAG.sub(b"", _XML_BREAK.sub(b"\n", body))
            parts.append(joined.decode("utf-8", "ignore"))
        parts.append(name)
    return None, "\n".join(parts)


# Where an Office file keeps its text, in the order it is read.
_OFFICE_TEXT = re.compile(
    r"word/document\.xml|xl/sharedStrings\.xml|xl/worksheets/sheet1\.xml|ppt/slides/slide[1-3]\.xml"
)


class _StartUnreadError(Exception):
    """The file could not be downloaded just now, so nothing is known about its start."""


def _start_of(client: httpx.Client, ref: FileRef) -> str:
    """The first text of an attached document, for Q155; empty when it has none."""
    if ref.surface != "attachment" or _ext(ref.name) not in (".pdf", ".docx", ".xlsx", ".pptx"):
        return ""
    try:
        name, data = fetch_bytes(client, ref)
    except (PermissionError, OverflowError) as exc:
        _stop_if_graph_down(client, exc)
        return ""
    except (httpx.HTTPError, GraphPagingError) as exc:
        _stop_if_graph_down(client, exc)
        raise _StartUnreadError from exc
    kind = inspect_untrusted(name, data).kind
    if kind == KIND_PDF:
        return _pdf_probe(data)[1][: email_files.START_CHARS]
    if kind not in (KIND_DOCX, KIND_XLSX, KIND_PPTX):
        return ""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:  # already inspected
        parts = [zf.read(n) for n in sorted(zf.namelist()) if _OFFICE_TEXT.fullmatch(n)]
    text = b"\n".join(_XML_TAG.sub(b" ", part) for part in parts).decode("utf-8", "ignore")
    return " ".join(html.unescape(text).split())[: email_files.START_CHARS]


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
            for idx in range(len(doc)):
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
        probe = data.decode("utf-8", "ignore")
    if probe and contains_secret(probe, None):
        insp.gap = GAP_SECRET
        return insp
    insp.kind = kind
    insp.passages = max(1, len(probe) // CHARS_PER_PASSAGE)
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


class GraphUnavailableError(RuntimeError):
    """Microsoft sign-in or Graph is down: says nothing about any one file."""


def _lookup_get(
    client: httpx.Client, url: str, params: dict[str, str], remaining: Callable[[], float] | None
) -> httpx.Response:
    if remaining is None:
        return client.get(url, params=params)
    try:
        return client.get(url, params=params, timeout=min(30.0, remaining()))
    finally:
        remaining()


def _stop_if_graph_down(
    client: httpx.Client, exc: Exception, *, remaining: Callable[[], float] | None = None
) -> None:
    """Raise when a failed read is an outage, not this file's own fault (#1831).

    One cheap read tells them apart, so an outage never uses up a file's
    attempts and one bad file never stops the rest.
    """
    if isinstance(exc, PermissionError):
        if exc.args[:1] != (401,):
            return
    elif not isinstance(exc, httpx.HTTPError):
        return
    try:
        status = _lookup_get(
            client, f"{GRAPH}/sites/root", {"$select": "id"}, remaining
        ).status_code
    except httpx.HTTPError as probe:
        raise GraphUnavailableError(type(probe).__name__) from exc
    if status in (401, 429) or status >= 500:
        raise GraphUnavailableError(f"status {status}") from exc


class ShortLinkError(PermissionError):
    """A short sharing link with no path that read-only app access cannot open."""


# ``/:x:/r/sites/...`` is the same path behind Office's "open in app" prefix.
_SITE_ROOT = re.compile(r"^(?:/:[a-z]:/r)?/(sites|teams|personal)/([^/]+)(/.*)?$")


def _path_item_url(
    client: httpx.Client, url: str, *, remaining: Callable[[], float] | None = None
) -> str | None:
    """Graph item URL for a path-style SharePoint/OneDrive link, else None."""
    parsed = urlparse(url)
    path = unquote(parsed.path)
    m = _SITE_ROOT.match(path)
    if not m or not m.group(3) or m.group(3).startswith("/_layouts/"):
        return None
    host = parsed.hostname or ""
    site_path = f"/{m.group(1)}/{m.group(2)}"
    site = _lookup_get(
        client, f"{GRAPH}/sites/{host}:{quote(site_path)}", {"$select": "id"}, remaining
    )
    if site.status_code in (401, 403, 404, 410):
        raise PermissionError(site.status_code)
    site.raise_for_status()
    try:
        drives = list(
            graph_pages(
                client,
                f"{GRAPH}/sites/{site.json()['id']}/drives",
                {"$select": "id,webUrl"},
                remaining=remaining,
            )
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in _DENIED:
            raise PermissionError(exc.response.status_code) from exc
        raise
    # ``path`` is already decoded once: a literal "%20" in a name must survive.
    # SharePoint addresses ignore case; the file part keeps the link's spelling.
    full = f"https://{host}{site_path}{m.group(3)}".rstrip("/")
    best: tuple[int, str, str] | None = None
    for d in drives:
        web = unquote(str(d.get("webUrl") or "")).rstrip("/")
        if web and (full + "/").casefold().startswith((web + "/").casefold()):
            if best is None or len(web) > best[0]:
                best = (len(web), str(d["id"]), full[len(web) + 1 :])
    if best is None or not best[2]:
        return None
    return f"{GRAPH}/drives/{best[1]}/root:/{quote(best[2])}"


def shared_meta(
    client: httpx.Client,
    url: str,
    cap: int = MAX_FILE_BYTES,
    *,
    remaining: Callable[[], float] | None = None,
) -> dict[str, Any]:
    """Graph metadata for a tenant file link (read-only; no bytes).

    App-only ``Files.Read.All`` cannot redeem ``/shares`` links, so a link that
    names its site and file path is opened by that path instead. Short sharing
    links (``/:x:/s/...``, ``Doc.aspx?sourcedoc=``) carry no path: they still
    try ``/shares`` and, when refused, become a ``short_link`` gap.
    """
    select = {"$select": "id,name,size,file,folder,parentReference"}
    located = _path_item_url(client, url, remaining=remaining)
    if located:
        meta = _lookup_get(client, located, select, remaining)
        if meta.status_code in (401, 403, 404, 410):
            raise PermissionError(meta.status_code)
    else:
        meta = _lookup_get(
            client, f"{GRAPH}/shares/{_share_id(url)}/driveItem", select, remaining
        )
        if meta.status_code in (401, 403, 404, 410):
            raise ShortLinkError(meta.status_code)
    meta.raise_for_status()
    body = meta.json()
    if body.get("folder") is not None:
        raise NotAFileError
    if int(body.get("size") or 0) > cap:
        raise OverflowError
    return body


# "Everyone except external users" and "Everyone", as SharePoint names them.
_ALL_STAFF_LOGIN = re.compile(
    r"(?i)^(?:c:0-\.f\|rolemanager\|spo-grid-all-users/|c:0\(\.s\|true$)"
)


def _grant_live(grant: dict[str, Any]) -> bool:
    """A grant that gives reading rights now; anything unreadable does not count."""
    if not {"read", "write", "owner"} & set(grant.get("roles") or []):
        return False
    if grant.get("hasPassword") or (grant.get("link") or {}).get("preventsDownload"):
        return False
    expires = grant.get("expirationDateTime")
    if not expires or str(expires).startswith("0001-"):  # Graph's "never"
        return True
    when = datetime.fromisoformat(str(expires))
    return (when if when.tzinfo else when.replace(tzinfo=UTC)) > datetime.now(UTC)


def file_audience(
    client: httpx.Client,
    meta: dict[str, Any],
    sender: str | None,
    *,
    raise_refusal: bool = False,
    remaining: Callable[[], float] | None = None,
) -> str | None:
    """Who Microsoft shows may open the item in ``meta`` (#2080).

    ``"company"``: a live link open to the whole company, or a grant to all staff.
    ``"sender"``: ``sender`` (a Microsoft user id) owns the drive or is named on
    the item. ``None``: neither is shown, which includes access through a group,
    because Graph does not say who is in it. Oracle's own right to read a file
    never counts. A file only its ``"sender"`` may open is still read, by owner
    decision Q65 (2026-12-24): answers use it, and ``mail_privacy`` hides its text
    and name from everybody. Do not require ``"company"``. Raises httpx or paging
    errors when Graph gave no answer, and with ``raise_refusal`` also when it would
    not list the permissions.
    """
    drive = str((meta.get("parentReference") or {}).get("driveId") or "")
    item = str(meta.get("id") or "")
    if not drive or not item:
        return None
    base = f"{GRAPH}/drives/{quote(drive, safe='')}"
    wanted = (sender or "").casefold()
    named = False
    try:
        for grant in graph_pages(
            client,
            f"{base}/items/{quote(item, safe='')}/permissions",
            require_value=True,
            remaining=remaining,
        ):
            if not _grant_live(grant):
                continue
            if (grant.get("link") or {}).get("scope") in ("organization", "anonymous"):
                return "company"
            for who in [
                grant.get("grantedToV2") or {},
                *(grant.get("grantedToIdentitiesV2") or []),
            ]:
                login = str((who.get("siteUser") or {}).get("loginName") or "")
                if _ALL_STAFF_LOGIN.match(login):
                    return "company"
                user = str((who.get("user") or {}).get("id") or "").casefold()
                named = named or bool(wanted and user == wanted)
        if named:
            return "sender"
    except httpx.HTTPStatusError as exc:
        if raise_refusal or exc.response.status_code not in (403, 404, 410):
            raise
    except (AttributeError, TypeError, ValueError):
        return None  # an answer that cannot be read proves nothing
    if not wanted:
        return None
    owner = _lookup_get(client, base, {"$select": "id,owner"}, remaining)
    if owner.status_code in (403, 404, 410):
        return None
    owner.raise_for_status()
    try:
        owner_id = str(owner.json()["owner"]["user"]["id"]).casefold()
    except (KeyError, TypeError, ValueError):
        return None  # a team site's drive belongs to no one person
    return "sender" if owner_id == wanted else None


def mail_files(client: httpx.Client, mailbox: str, message_id: str) -> list[FileRef]:
    base = f"{GRAPH}/users/{quote(mailbox)}/messages/{quote(message_id, safe='')}/attachments"
    try:
        listed = list(
            graph_pages(
                client,
                base,
                {"$select": "id,name,contentType,size,isInline"},
                require_value=True,
            )
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code in _DENIED:
            raise PermissionError(exc.response.status_code) from exc
        raise
    out: list[FileRef] = []
    for att in listed:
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
    name: str | None = None,
) -> int:
    """Upsert one file row; the caller checked under the lock that the message is live."""
    row = conn.execute(
        "INSERT INTO cmap.message_file (origin, message_ref, thread_key, file_ref, surface, "
        "name_key, sha256, status, gap_reason, source_id) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::uuid) "
        "ON CONFLICT (origin, message_ref, file_ref) DO UPDATE SET "
        "thread_key = EXCLUDED.thread_key, "
        "surface = EXCLUDED.surface, name_key = EXCLUDED.name_key, "
        "sha256 = EXCLUDED.sha256, status = EXCLUDED.status, gap_reason = EXCLUDED.gap_reason, "
        "source_id = EXCLUDED.source_id, revision_of = NULL, "
        "replaced_source_id = CASE WHEN cmap.message_file.source_id IS NOT NULL "
        "AND cmap.message_file.source_id IS DISTINCT FROM EXCLUDED.source_id "
        "THEN cmap.message_file.source_id ELSE cmap.message_file.replaced_source_id END, "
        # Attempts count one unbroken run of the same failure.
        "attempts = CASE WHEN cmap.message_file.gap_reason IS NOT DISTINCT FROM "
        "EXCLUDED.gap_reason THEN cmap.message_file.attempts + 1 ELSE 1 END, "
        "updated_at = now() RETURNING attempts",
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
    return int(row[0])


def _lock_message(conn: Any, origin: str, message_ref: str) -> str | None:
    """Take the intake lock; return a live message's current thread, else None."""
    from brain.intake.retract import lock_intake_source_changes  # noqa: PLC0415

    lock_intake_source_changes(conn)
    row = conn.execute(
        "SELECT thread_key FROM cmap.intake_item WHERE origin = %s AND external_id = %s "
        "AND retracted_at IS NULL AND drop_reason IS DISTINCT FROM 'secret'",
        (origin, message_ref),
    ).fetchone()
    return row[0] if row else None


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


def has_usable_carrier(conn: Any, source_id: str) -> bool:
    """True while something other than a withdrawn or quarantined message holds the file.

    Counts a file uploaded by hand, any live link that is not a message (a
    ClickUp task or document) and is not itself quarantined, and a live message whose conversation is not
    quarantined and, for mail, whose copy is still usable. A message held as
    private or secret never counts. A conversation not assembled yet has no
    source, or a retracted one while it is rebuilt, and still counts (#1661).
    """
    return bool(
        conn.execute(
            "SELECT 1 FROM cmap.source s WHERE s.id = %(id)s::uuid AND s.origin IS NULL "
            "UNION ALL "
            "SELECT 1 FROM cmap.source_parent_link l WHERE l.source_id = %(id)s::uuid "
            "  AND l.retracted_at IS NULL AND l.parent_type <> 'message' "
            "  AND l.locator->'acl'->>'scope' IS DISTINCT FROM 'quarantined' "
            "UNION ALL "
            "SELECT 1 FROM cmap.source_parent_link l "
            "JOIN cmap.intake_item i ON i.origin = l.origin "
            "  AND i.external_id = l.parent_id AND i.retracted_at IS NULL "
            "  AND NOT i.restricted_review AND i.drop_reason IS DISTINCT FROM 'secret' "
            "LEFT JOIN cmap.intake_thread t ON t.origin = i.origin "
            "  AND t.thread_key = i.thread_key "
            "LEFT JOIN cmap.source ts ON ts.id = t.source_id "
            "WHERE l.source_id = %(id)s::uuid AND l.parent_type = 'message' "
            "  AND l.retracted_at IS NULL "
            "  AND ts.visibility_scope IS DISTINCT FROM 'quarantined' "
            "  AND (i.origin <> 'email' OR NOT EXISTS ("
            "    SELECT 1 FROM cmap.mail_occurrence mo WHERE mo.intake_item_id = i.id"
            "  ) OR EXISTS ("
            "    SELECT 1 FROM cmap.mail_occurrence mo "
            "    LEFT JOIN cmap.mailbox_freshness mf ON mf.tenant_id = mo.tenant_id "
            "      AND mf.mailbox = mo.mailbox "
            "    WHERE mo.intake_item_id = i.id AND mo.removed_at IS NULL "
            "      AND COALESCE(mf.state, 'fresh') <> 'denied'"
            "  )) LIMIT 1",
            {"id": source_id},
        ).fetchone()
    )


def _refresh_revisions(conn: Any, origin: str, thread_key: str, key: str | None) -> None:
    """Link same-named files of one conversation in send order.

    Recomputed for every one of them: the sweep reads newest mail first, so an
    older version often arrives after the newer one it precedes (#1545).
    """
    if not key:
        return
    conn.execute(
        "UPDATE cmap.message_file f SET revision_of = ("
        "  SELECT p.source_id FROM cmap.message_file p "
        "  JOIN cmap.intake_item pi ON pi.origin = p.origin AND pi.external_id = p.message_ref "
        "  JOIN cmap.source s ON s.id = p.source_id AND s.retracted_at IS NULL "
        "  WHERE p.origin = f.origin AND p.thread_key = f.thread_key "
        "  AND p.name_key = f.name_key AND p.status = 'ready' AND p.sha256 <> f.sha256 "
        "  AND (pi.sent_at, pi.external_id) < (i.sent_at, i.external_id) "
        "  ORDER BY pi.sent_at DESC, pi.external_id DESC, p.file_ref LIMIT 1) "
        "FROM cmap.intake_item i WHERE i.origin = f.origin AND i.external_id = f.message_ref "
        "AND f.origin = %s AND f.thread_key = %s AND f.name_key = %s AND f.status = 'ready'",
        (origin, thread_key, key),
    )


def store_file(
    conn: Any,
    origin: str,
    message_ref: str,
    ref: FileRef,
    name: str,
    data: bytes,
    *,
    mail_text: str | None = None,
) -> dict[str, Any]:
    """Inspect, screen and store one file. The caller commits, ending the intake lock.

    ``mail_text`` is the check's answer about the email; the reader looks for it.
    """
    insp = inspect_untrusted(name, data)
    if insp.gap:
        thread_key = _lock_message(conn, origin, message_ref)
        if thread_key is None:
            return {"status": "withdrawn"}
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
    storage_path = f"{origin}/files/{sha}/{_safe_storage_name(name)}"
    # One stored object per set of bytes, at the path its source row names: a
    # second copy under another name would never be deleted with the source.
    held = conn.execute(
        "SELECT id::text, storage_path, retracted_at IS NULL FROM cmap.source "
        "WHERE sha256 = %s",
        (sha,),
    ).fetchone()
    if held is not None:
        storage_path = held[1]
    uploaded = held is None or not held[2]
    if uploaded:
        storage_mod.get_storage().upload(storage_path, data, "application/octet-stream")
    thread_key = _lock_message(conn, origin, message_ref)
    if thread_key is None:
        # Withdrawn during the download: leave no stored copy nothing tracks.
        if uploaded and not conn.execute(
            "SELECT 1 FROM cmap.source WHERE sha256 = %s AND retracted_at IS NULL", (sha,)
        ).fetchone():
            storage_mod.get_storage().delete(storage_path)
        return {"status": "withdrawn"}
    had = conn.execute(
        "SELECT sha256 FROM cmap.message_file WHERE origin = %s AND message_ref = %s "
        "AND file_ref = %s AND status = 'ready'",
        (origin, message_ref, ref.file_ref),
    ).fetchone()
    scope, allowed, qreason = _scope(conn, origin, thread_key)
    if scope == "quarantined" and held is not None and has_usable_carrier(conn, held[0]):
        # Consistent with retract.quarantine_or_revoke_source (#1660): a file
        # stays usable while another live, unquarantined message carries it.
        scope, allowed, qreason = "workspace", [], None
    locator = {
        "surface": ref.surface,
        "message": message_ref,
        "thread_key": thread_key,
        **insp.flags,
    }
    if mail_text is not None:
        locator[email_files.VERDICT] = mail_text
    label = "Mail" if origin == "email" else "Teams"
    title_name = posixpath.basename(name.replace("\\", "/")) or "file"
    outcome, source_id = upsert_provider_source(
        conn,
        origin=origin,
        workspace_id=WORKSPACE,
        item_type=ITEM_TYPE,
        # One source per version: a replaced file is a new source to read, and the
        # old one stays while another message carries it (see withdraw_message_files).
        provider_id=f"{message_ref}:{ref.file_ref}:{sha[:16]}",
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
            "AND visibility_scope = 'quarantined' AND file_check IS DISTINCT FROM 'private' "
            "AND origin IN ('email', 'teams_chat') AND provider_item_type = %s "
            "RETURNING read_state",
            (source_id, ITEM_TYPE),
        ).fetchone()
        unquarantined = bool(row and row[0] == "queued")
    if origin != "email" or mail_text == email_files.READ:
        # Left unread for the emails that carried it so far; this message allows it.
        unquarantined |= bool(
            conn.execute(
                "UPDATE cmap.source SET read_state = 'queued', read_error = NULL "
                "WHERE id = %s::uuid AND read_state = 'skipped' AND read_error = %s "
                "RETURNING id",
                (source_id, email_files.SKIPPED),
            ).fetchone()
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
    _refresh_revisions(conn, origin, thread_key, key)
    queued = scope != "quarantined" and (outcome == "created" or unquarantined)
    if queued:
        insert_job(conn, "read_source", {"source_id": source_id}, lane=MAIN_LANE)
    return {
        "status": outcome,
        "source_id": source_id,
        "new": had is None or had[0] != sha,
        "passages": insp.passages if queued else 0,
    }


def withdraw_message_files(
    conn: Any, origin: str, message_ref: str, *, keep: list[str] | None = None
) -> list[str]:
    """Drop one message's links to its files; retract a file nothing usable carries.

    Called inside the caller's transaction whenever a message is withdrawn, and
    with ``keep`` (the files still on it) after an edited message is re-read.
    A file still linked only from quarantined conversations is quarantined.
    Returns the source ids taken out of use.
    """
    from brain.intake.retract import (  # noqa: PLC0415
        quarantine_or_revoke_source,
        retract_or_delete_source_data,
    )

    if keep is None:
        conn.execute(
            "UPDATE cmap.message_file SET status = 'withdrawn', updated_at = now() "
            "WHERE origin = %s AND message_ref = %s",
            (origin, message_ref),
        )
    else:
        conn.execute(
            "DELETE FROM cmap.message_file WHERE origin = %s AND message_ref = %s "
            "AND file_ref <> ALL(%s::text[])",
            (origin, message_ref, keep),
        )
    linked = conn.execute(
        "UPDATE cmap.source_parent_link l SET retracted_at = now() "
        "WHERE l.origin = %s AND l.workspace_id = %s AND l.parent_type = 'message' "
        "AND l.parent_id = %s AND l.retracted_at IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM cmap.message_file f WHERE f.origin = l.origin "
        "AND f.message_ref = l.parent_id AND f.source_id = l.source_id "
        "AND f.status = 'ready') RETURNING l.source_id::text",
        (origin, WORKSPACE, message_ref),
    ).fetchall()
    unusable = [
        sid for sid in dict.fromkeys(r[0] for r in linked) if not has_usable_carrier(conn, sid)
    ]
    orphaned = []
    for sid in unusable:
        if conn.execute(
            "SELECT 1 FROM cmap.source_parent_link WHERE source_id = %s::uuid "
            "AND retracted_at IS NULL LIMIT 1",
            (sid,),
        ).fetchone():
            quarantine_or_revoke_source(conn, sid, "no_usable_carrier")
        else:
            orphaned.append(sid)
    if orphaned:
        # A file this message now carries in another copy was replaced, not lost.
        replaced_by = dict(
            conn.execute(
                "SELECT replaced_source_id::text, source_id::text FROM cmap.message_file "
                "WHERE origin = %s AND message_ref = %s AND status = 'ready' "
                "AND source_id IS NOT NULL AND replaced_source_id = ANY(%s::uuid[])",
                (origin, message_ref, orphaned),
            ).fetchall()
        )
        retract_or_delete_source_data(conn, orphaned, replaced_by=replaced_by)
    return unusable


def withhold_private_paper(conn: Any, source_id: str, kind: str) -> None:
    """One person's private paper, seen when the file was read (``private_papers``).

    A new email or Teams file is removed and only the gap stays. A ClickUp file,
    a workbook being reread by sheet, or a file read before the check existed,
    is closed to everyone so a wrong answer can be undone and ClickUp is not
    asked for the same file again.
    """
    from brain.intake.private_papers import VERSION  # noqa: PLC0415
    from brain.visibility import close_private_paper  # noqa: PLC0415

    if not conn.execute(
        "SELECT EXISTS (SELECT 1 FROM cmap.chunk WHERE source_id = s.id) OR s.origin = 'clickup' "
        "OR EXISTS (SELECT 1 FROM cmap.source_parent_link l "
        "WHERE l.source_id = s.id AND l.locator ? 'read_sheets') "
        "FROM cmap.source s WHERE s.id = %s::uuid",
        (source_id,),
    ).fetchone()[0]:
        withhold_secret_file(conn, source_id, gap=f"{GAP_PRIVATE}:{kind}")
        return
    close_private_paper(conn, source_id)
    conn.execute(
        "UPDATE cmap.source SET file_check = 'private', file_check_version = %s, "
        "file_check_at = now(), read_state = 'skipped', read_error = %s WHERE id = %s::uuid",
        (VERSION, f"skipped:{GAP_PRIVATE}", source_id),
    )


def withhold_secret_file(conn: Any, source_id: str, *, gap: str = GAP_SECRET) -> None:
    """A credential found only when the file was read: remove the file, keep the gap."""
    from brain.intake.retract import retract_or_delete_source_data  # noqa: PLC0415

    conn.execute(
        "UPDATE cmap.message_file SET status = 'gap', gap_reason = %s, name_key = NULL, "
        "sha256 = NULL, source_id = NULL, updated_at = now() WHERE source_id = %s::uuid",
        (gap, source_id),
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

# A Teams edit that took off the last file leaves nothing for the query above to
# match, so find the message by the file Oracle still holds for it (#2052).
_PENDING_EMPTIED_SQL = """
WITH held AS MATERIALIZED (
  SELECT DISTINCT message_ref FROM cmap.message_file
  WHERE origin = 'teams_chat' AND status = 'ready')
SELECT i.id::text, i.origin, i.external_id, i.thread_key, i.raw
FROM held JOIN cmap.intake_item i
  ON i.origin = 'teams_chat' AND i.external_id = held.message_ref
WHERE i.retracted_at IS NULL AND i.files_scanned_at IS NULL
  AND i.drop_reason IS DISTINCT FROM 'secret'
LIMIT %s
"""

# Graph says "no attachments" for mail whose only files are pictures pasted in
# the body. Read from this date on (#1545); older mail would be a bulk paid run.
# Keep the predicate aligned with sql/098.
_PENDING_INLINE_SQL = """
SELECT i.id::text, i.origin, i.external_id, i.thread_key, i.raw
FROM cmap.intake_item i
WHERE i.origin = 'email' AND i.retracted_at IS NULL
  AND i.files_scanned_at IS NULL AND i.drop_reason IS DISTINCT FROM 'secret'
  AND i.sent_at >= '2026-12-24T00:00:00Z'::timestamptz
  AND COALESCE(i.raw->>'hasAttachments', 'false') <> 'true'
  AND COALESCE(i.raw->'body'->>'content', '') LIKE '%%[cid:%%'
ORDER BY i.sent_at DESC
LIMIT %s
"""


def _mail_refs(conn: Any, client: httpx.Client, item_id: str) -> list[FileRef]:
    """Files on one mail, from the first mailbox copy that can still be opened."""
    copies = conn.execute(
        "SELECT o.mailbox, o.provider_id FROM cmap.mail_occurrence o "
        "LEFT JOIN cmap.mailbox_freshness f ON f.tenant_id = o.tenant_id "
        "AND f.mailbox = o.mailbox "
        "WHERE o.intake_item_id = %s::uuid AND o.removed_at IS NULL "
        "ORDER BY COALESCE(f.state, 'fresh') = 'denied', o.last_verified_at DESC",
        (item_id,),
    ).fetchall()
    conn.commit()  # no open transaction while Graph answers
    denied: PermissionError | None = None
    for mailbox, provider_id in copies:
        try:
            return mail_files(client, mailbox, provider_id)
        except PermissionError as exc:
            denied = exc
    if denied is not None:
        raise denied
    return []


def capture_message(  # noqa: C901 - over the limit before the check existed
    conn: Any, client: httpx.Client, row: tuple, *, judge: Any = None
) -> dict[str, int]:
    """Capture every file on one message, committing after each file.

    Links pasted into a Teams message are read only when ``judge`` (default:
    the cheap relevance gate in ``teams_links``) says the chat makes the file
    look like company business; otherwise the skip and its reason are recorded.
    Files on an email wait for the same kind of answer about the email's text;
    files already read stay read.
    ``passages`` estimates the paid reading queued.
    """
    item_id, origin, message_ref, thread_key, raw = row
    counts = {"ready": 0, "gap": 0, "retry": 0, "skipped": 0, "passages": 0}

    def note_gap(ref: FileRef, gap: str) -> bool:
        """Record why a file was not read; False when the message was withdrawn."""
        thread = _lock_message(conn, origin, message_ref)
        if thread is None:
            conn.commit()
            return False
        attempts = _record(conn, origin, message_ref, thread, ref, status="gap", gap=gap)
        conn.commit()
        if gap in (GAP_FETCH, GAP_UNJUDGED) and attempts < MAX_ATTEMPTS:
            counts["retry"] += 1
        elif gap.startswith(GAP_NOT_RELEVANT):
            counts["skipped"] += 1
        else:
            counts["gap"] += 1
        return True

    sender: str | None = None
    if origin == "teams_chat":
        found = conn.execute(
            "SELECT author_ref FROM cmap.intake_item WHERE id = %s::uuid", (item_id,)
        ).fetchone()
        conn.commit()  # no open transaction while Graph answers
        sender = found[0] if found else None
    refs: list[FileRef] | None = None
    whole = FileRef("*", "message", "")
    try:
        if origin == "email":
            refs = _mail_refs(conn, client, item_id)
        else:
            refs = teams_files(raw or {})
    except PermissionError as exc:
        _stop_if_graph_down(client, exc)
        if not note_gap(whole, GAP_DENIED):
            return counts
    except (httpx.HTTPError, GraphPagingError, ValueError) as exc:
        _stop_if_graph_down(client, exc)
        if not note_gap(whole, GAP_FETCH) or counts["retry"]:
            return counts
    new_named = False
    held: set[str] = set()
    answers: dict[str, str] = {}
    unread: set[str] = set()
    if origin == "email" and refs:
        held, text = _mail_context(conn, item_id, message_ref, raw)
        # Check before storing anything so an outage cannot interrupt a partial capture.
        for ref in refs:
            if ref.gap is not None:
                continue
            try:
                verdict = email_files.judge_file(
                    text,
                    ref.name or "unnamed attachment",
                    (raw or {}).get("subject"),
                    str if ref.file_ref in held else partial(_start_of, client, ref),
                )
            except _StartUnreadError:
                if not note_gap(ref, GAP_FETCH):
                    return counts
                unread.add(ref.file_ref)
                continue
            if verdict is None:
                if ref.file_ref not in held:
                    note_gap(ref, GAP_UNJUDGED)
                raise email_files.JudgeUnavailableError("email attachment check")
            answers[ref.file_ref] = verdict[1]
    for ref in refs or []:
        if ref.file_ref in unread:
            continue  # tried again later, like any failed download
        gap = ref.gap
        mail_text = answers.get(ref.file_ref)
        if origin == "email" and gap is None and mail_text != email_files.READ:
            if ref.file_ref in held:
                counts["skipped"] += 1
                continue  # preserve the stored copy without fetching it again
            gap = f"{GAP_NOT_RELEVANT}:{mail_text}"[:80]
        name, data = "", b""
        if gap is None:
            try:
                if ref.surface in ("link", "reference"):
                    # Check, judge and download one and the same item.
                    ref.metadata = shared_meta(client, str(ref.url))
                    if file_audience(client, ref.metadata, sender) is None:
                        gap = GAP_NOT_SHARED
                if gap is None and ref.surface == "link":
                    gap = _judge_link(conn, ref, raw, item_id, thread_key, judge)
                    conn.commit()
                if gap is None:
                    name, data = fetch_bytes(client, ref)
            except ShortLinkError:
                gap = GAP_SHORT_LINK
            except NotAFileError:
                gap = GAP_NOT_FILE
            except PermissionError as exc:
                _stop_if_graph_down(client, exc)
                gap = GAP_DENIED
            except OverflowError:
                gap = GAP_OVERSIZED
            except (httpx.HTTPError, GraphPagingError) as exc:
                _stop_if_graph_down(client, exc)
                gap = GAP_FETCH
        if gap is not None:
            if not note_gap(ref, gap):
                return counts
            continue
        out = store_file(conn, origin, message_ref, ref, name, data, mail_text=mail_text)
        conn.commit()
        if out["status"] == "withdrawn":
            return counts
        if out["status"] == "gap":
            counts["gap"] += 1
            continue
        counts["ready"] += 1
        counts["passages"] += out["passages"]
        new_named |= out["new"] and ref.surface in ("attachment", "reference", "link")
    thread = _lock_message(conn, origin, message_ref)
    if thread is None:
        conn.commit()
        return counts
    if refs is not None:
        # An edit may have taken files off the message since the last read.
        withdraw_message_files(conn, origin, message_ref, keep=[r.file_ref for r in refs])
    else:
        conn.execute(
            "DELETE FROM cmap.message_file WHERE origin = %s AND message_ref = %s "
            "AND status = 'withdrawn'",
            (origin, message_ref),
        )
    current = conn.execute(
        "SELECT raw FROM cmap.intake_item WHERE id = %s::uuid", (item_id,)
    ).fetchone()
    if not counts["retry"] and current is not None and current[0] == raw:
        # Edited while it was being read: leave it for the next sweep.
        conn.execute(
            "UPDATE cmap.intake_item SET files_scanned_at = now() WHERE id = %s::uuid",
            (item_id,),
        )
    if counts["ready"] or counts["gap"] or counts["skipped"]:
        from brain.intake.reopen import reopen_on_change  # noqa: PLC0415

        with conn.cursor() as cur:
            reopen_on_change(cur, origin, thread)
    if new_named:
        # The gate judged this conversation without the file; let it look again.
        conn.execute(
            # Clearing the digest also refuses a verdict already being decided.
            "UPDATE cmap.intake_thread SET verdict = 'pending', input_digest = NULL, "
            "updated_at = now() WHERE origin = %s AND thread_key = %s "
            "AND verdict IN ('dropped', 'pending')",
            (origin, thread),
        )
    conn.commit()
    return counts


def _mail_context(
    conn: Any, item_id: str, message_ref: str, raw: dict[str, Any] | None
) -> tuple[set[str], str]:
    """Stored files and the sender's text for individual file checks."""
    held = {
        r[0]
        for r in conn.execute(
            "SELECT file_ref FROM cmap.message_file WHERE origin = 'email' "
            "AND message_ref = %s AND status = 'ready'",
            (message_ref,),
        ).fetchall()
    }
    body = conn.execute(
        "SELECT body_text FROM cmap.intake_item WHERE id = %s::uuid", (item_id,)
    ).fetchone()
    conn.commit()  # no open transaction while the model answers
    return held, email_files.email_text(body[0] if body else None, raw)


def _judge_link(
    conn: Any,
    ref: FileRef,
    raw: dict[str, Any],
    item_id: str,
    thread_key: str,
    judge: Any,
) -> str | None:
    """Return ``None`` to read the link, a ``not_relevant:<reason>`` gap, or GAP_UNJUDGED."""
    from brain.intake import teams_links  # noqa: PLC0415

    # Screen the actual item's name, even for named URLs.
    ref.name = str((ref.metadata or {}).get("name") or "")
    if not ref.name:
        return GAP_UNJUDGED
    context = teams_links.chat_context(conn, item_id, thread_key, raw)
    verdict = (judge or teams_links.judge_relevance)(context, ref.name)
    if verdict is None:
        return GAP_UNJUDGED
    relevant, reason = verdict
    return None if relevant else f"{GAP_NOT_RELEVANT}:{reason}"[:80]


def _requeue_teams_gaps_once(
    conn: Any, marker: str, surfaces: list[str], gap: str
) -> None:
    """Rescan messages holding one kind of old gap, once ever, without clearing it."""
    conn.execute(
        "WITH recovery AS ("
        "  UPDATE cmap.connector_state "
        "  SET cursor = cursor || jsonb_build_object(%(m)s::text, true) "
        "  WHERE origin = 'teams_chat' AND NOT (cursor ? %(m)s::text) "
        "  RETURNING origin"
        ") "
        "UPDATE cmap.intake_item i SET files_scanned_at = NULL FROM recovery "
        "WHERE i.origin = recovery.origin AND i.retracted_at IS NULL "
        "AND i.files_scanned_at IS NOT NULL AND i.drop_reason IS DISTINCT FROM 'secret' "
        "AND EXISTS (SELECT 1 FROM cmap.message_file f WHERE f.origin = i.origin "
        "AND f.message_ref = i.external_id AND f.surface = ANY(%(s)s) "
        "AND f.status = 'gap' AND f.gap_reason = %(g)s)",
        {"m": marker, "s": surfaces, "g": gap},
    )


def _requeue_restored(conn: Any) -> None:
    """A withdrawn message that came back gets its files back (#1545)."""
    conn.execute(
        "UPDATE cmap.intake_item i SET files_scanned_at = NULL "
        "FROM cmap.message_file f WHERE f.status = 'withdrawn' "
        "AND i.origin = f.origin AND i.external_id = f.message_ref "
        "AND i.retracted_at IS NULL AND i.files_scanned_at IS NOT NULL "
        "AND i.drop_reason IS DISTINCT FROM 'secret'"
    )


def sweep(conn: Any, client: httpx.Client, *, limit: int = 200) -> dict[str, Any]:
    """Capture files on up to ``limit`` collected messages.

    Reading the files costs money, so one sweep stops starting new messages once
    its estimate reaches ``BRAIN_INTAKE_MAX_USD``; the rest wait for the next one.
    """
    from brain.intake.ingest import estimated_usd_per_thread_passage  # noqa: PLC0415

    report: dict[str, Any] = {
        "messages": 0,
        "ready": 0,
        "gap": 0,
        "retry": 0,
        "skipped": 0,
        "passages": 0,
        "failed": 0,
    }
    settings = get_settings()
    cap = settings.brain_intake_max_usd
    if not cap or cap <= 0:
        report["stopped"] = "no_spend_cap"
        return report
    rate = estimated_usd_per_thread_passage(settings, None)
    conn.execute("SET LOCAL statement_timeout = '5min'")  # ends at the commit below
    _requeue_teams_gaps_once(conn, "teams_link_content_recovery", ["link"], GAP_DENIED)
    _requeue_teams_gaps_once(
        conn, "teams_reference_access_recovery", ["reference"], GAP_DENIED
    )
    # #1761: "/:x:/r/sites/..." links name their file but were taken for short links.
    _requeue_teams_gaps_once(
        conn, "teams_path_link_recovery", ["link", "reference"], GAP_SHORT_LINK
    )
    _requeue_restored(conn)
    emptied = conn.execute(_PENDING_EMPTIED_SQL, (limit,)).fetchall()
    first = {row[0] for row in emptied}
    rows = emptied + [
        row
        for row in conn.execute(_PENDING_SQL, (limit - len(emptied),)).fetchall()
        if row[0] not in first
    ]
    if len(rows) < limit:
        rows += conn.execute(_PENDING_INLINE_SQL, (limit - len(rows),)).fetchall()
    conn.commit()
    for row in rows:
        if report["passages"] * rate >= cap:
            report["stopped"] = "spend_cap"
            break
        try:
            counts = capture_message(conn, client, row)
        except (GraphUnavailableError, email_files.JudgeUnavailableError) as exc:
            conn.rollback()
            logger.warning("message_files: sweep stopped, %s (%s)", type(exc).__name__, exc)
            report["deferred"] = type(exc).__name__
            break
        except Exception as exc:  # noqa: BLE001 - one message never stops the rest
            conn.rollback()
            logger.warning("message_files: capture failed (%s)", type(exc).__name__)
            report["failed"] += 1
            continue
        report["messages"] += 1
        for k, v in counts.items():
            report[k] += v
    return report


MAX_ACCESS_SAMPLE = 500
ACCESS_COUNT_SECONDS = 600


def count_file_access(
    pool: Any, client: httpx.Client, *, limit: int = 200
) -> dict[str, int]:
    """Count who may open a sample of the Teams files already stored (#2080).

    Changes no file: only counts are saved, on the Teams connector's cursor as
    ``file_access_counts``. Bounded in files and time, takes the same sample on
    every run, and holds no database connection while Graph answers. A file
    Graph will not answer for is ``unknown``, never open.
    """
    deadline = time.monotonic() + ACCESS_COUNT_SECONDS

    def remaining() -> float:
        left = deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("file access count reached its time limit")
        return left

    with pool.connection() as conn:
        rows = conn.execute(
            "SELECT f.file_ref, f.surface, i.author_ref, i.raw FROM cmap.message_file f "
            "JOIN cmap.intake_item i ON i.origin = f.origin "
            "AND i.external_id = f.message_ref "
            "WHERE f.origin = 'teams_chat' AND f.surface IN ('link', 'reference') "
            "AND f.status = 'ready' AND i.retracted_at IS NULL "
            "ORDER BY md5(f.message_ref || f.file_ref) LIMIT %s",
            (max(1, min(limit, MAX_ACCESS_SAMPLE)),),
        ).fetchall()
    counts: dict[str, int] = {"sample": len(rows), "checked": 0}
    for file_ref, surface, sender, raw in rows:
        found = "unknown"
        ref = next((r for r in teams_files(raw or {}) if r.file_ref == file_ref), None)
        try:
            remaining()
            if ref is not None and not ref.gap:
                found = (
                    file_audience(
                        client,
                        shared_meta(client, str(ref.url), remaining=remaining),
                        sender,
                        raise_refusal=True,
                        remaining=remaining,
                    )
                    or "not_proven"
                )
        except TimeoutError:
            counts["stopped_early"] = 1
            break
        except (
            NotAFileError,
            OverflowError,
            PermissionError,
            httpx.HTTPError,
            GraphPagingError,
            ValueError,
        ) as exc:
            try:
                _stop_if_graph_down(client, exc, remaining=remaining)
            except (GraphUnavailableError, TimeoutError):
                counts["stopped_early"] = 1
                break
        counts["checked"] += 1
        key = f"{surface}_{found}"
        counts[key] = counts.get(key, 0) + 1
    with pool.connection() as conn:
        conn.execute(
            "UPDATE cmap.connector_state SET cursor = cursor || "
            "jsonb_build_object('file_access_counts', %s::jsonb) "
            "WHERE origin = 'teams_chat'",
            (json.dumps(counts),),
        )
        conn.commit()
    return counts


# Older mail is a paid catch-up released in batches (owner ruling Q151, #2047): the recovery
# sets it aside in the same statement that marks it, so no ordinary run can open it first.
# In files_scanned_at this value means "parked on Q151, not opened". It is not a scan date.
PARKED_AT = "2000-01-01T00:00:00Z"
PARK_BEFORE = "2026-11-25T05:56:00Z"  # mail from here on was marked on December 25, 2026


def mark_mail_with_files(
    conn: Any, client: httpx.Client, mailbox: str, since: str
) -> int:
    """Recovery: flag collected messages Graph says carry files (rows stored before B3).

    Pages ids only; the sweep then captures them. Mail sent before ``PARK_BEFORE`` is
    parked instead and waits for a release. The caller commits.
    """
    url: str | None = (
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
            "'{hasAttachments}', 'true'::jsonb), files_scanned_at = CASE "
            "WHEN i.sent_at < %s::timestamptz THEN %s::timestamptz END "
            "FROM cmap.mail_occurrence o "
            "WHERE o.intake_item_id = i.id AND o.mailbox = %s AND o.provider_id = ANY(%s) "
            "AND i.files_scanned_at IS NULL "
            "AND COALESCE(i.raw->>'hasAttachments', 'false') <> 'true'",
            (PARK_BEFORE, PARKED_AT, mailbox, list(batch)),
        ).rowcount
        batch.clear()
        return n

    seen: set[str] = set()
    while url:
        if url in seen:
            raise GraphPagingError("Graph paging loop: a nextLink repeated")
        seen.add(url)
        # Stored provider ids are immutable ids; without this header Graph
        # returns another form of the id and nothing matches (#1545).
        page = get_retry(
            client, url, headers={"Prefer": 'IdType="ImmutableId"'}
        ).json()
        batch.extend(str(m["id"]) for m in page.get("value") or [] if m.get("id"))
        flagged += flush()
        url = page.get("@odata.nextLink")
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
    "count_file_access",
    "file_audience",
    "has_usable_carrier",
    "inspect_untrusted",
    "mark_mail_with_files",
    "mark_teams_links",
    "store_file",
    "sweep",
    "withdraw_message_files",
    "withhold_private_paper",
    "withhold_secret_file",
]
