"""Map an uploaded file to a source kind and reject hostile payloads.

Kind comes from the file extension plus the file's magic bytes; a file whose
bytes disagree with its extension is refused (plan step 2, adversarial table).
Office files are zip containers and are checked for zip-bomb sizes before the
intake accepts them.
"""

from __future__ import annotations

import io
import posixpath
import struct
import zipfile
from typing import BinaryIO

from PIL import Image

KIND_PDF = "pdf"
KIND_DOCX = "docx"
KIND_XLSX = "xlsx"
KIND_PPTX = "pptx"
KIND_TEXT = "text"
KIND_IMAGE = "image"
KIND_TRANSCRIPT = "transcript"
# Read-time kinds for delimited tables. A .csv/.tsv source is stored with
# kind ``text`` (the kinds ``cmap.source`` allows); ``read_kind`` routes it to
# the table reader when it is read.
KIND_CSV = "csv"
KIND_TSV = "tsv"
KIND_ZIP = "zip"
KIND_PSD = "psd"
KIND_AI = "ai"
KIND_KEYNOTE = "keynote"

VALID_KINDS = frozenset(
    {
        KIND_PDF,
        KIND_DOCX,
        KIND_XLSX,
        KIND_PPTX,
        KIND_TEXT,
        KIND_IMAGE,
        KIND_TRANSCRIPT,
    }
)

# The one expanded-size limit for Office files: intake checks it here and the
# reader (brain.read.office) enforces the same number, so a file accepted at
# upload is never refused for size when it is read.
MAX_OFFICE_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_IMAGE_PIXELS = 50_000_000
MAX_IMAGE_DIM = 12_000
MAX_ARCHIVE_MEMBERS = 100
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_ARCHIVE_RATIO = 50

_EXTENSION_KINDS: dict[str, str] = {
    ".pdf": KIND_PDF,
    ".docx": KIND_DOCX,
    ".xlsx": KIND_XLSX,
    ".pptx": KIND_PPTX,
    ".txt": KIND_TEXT,
    ".md": KIND_TEXT,
    ".csv": KIND_TEXT,
    ".tsv": KIND_TEXT,
    ".json": KIND_TEXT,
    ".log": KIND_TEXT,
    ".png": KIND_IMAGE,
    ".jpg": KIND_IMAGE,
    ".jpeg": KIND_IMAGE,
    ".gif": KIND_IMAGE,
    ".webp": KIND_IMAGE,
    ".svg": KIND_IMAGE,
    ".psd": KIND_IMAGE,
    ".zip": KIND_TEXT,
    ".key": KIND_TEXT,
    ".ai": KIND_TEXT,
    ".vtt": KIND_TRANSCRIPT,
}

_TABLE_EXTENSIONS: dict[str, str] = {".csv": KIND_CSV, ".tsv": KIND_TSV}
_ARCHIVE_TEXT_EXTENSIONS: dict[str, str] = {
    ".zip": KIND_ZIP,
    ".key": KIND_KEYNOTE,
    ".ai": KIND_AI,
}

_ZIP_KINDS = frozenset({KIND_DOCX, KIND_XLSX, KIND_PPTX})

_ZIP_MEMBER_PREFIX = {
    KIND_DOCX: "word/",
    KIND_XLSX: "xl/",
    KIND_PPTX: "ppt/",
}


class DetectError(ValueError):
    """Raised when a payload cannot be accepted as its declared kind."""


def _extension(filename: str) -> str:
    """Return the lowercased extension of ``filename``."""
    name = filename.replace("\\", "/").rsplit("/", 1)[-1]
    dot = name.rfind(".")
    if dot <= 0:
        return ""
    return name[dot:].lower()


def _is_psd(head: bytes) -> bool:
    """True when bytes begin with the Adobe Photoshop 8BPS magic."""
    return head.startswith(b"8BPS")


def _psd_dimensions(head: bytes) -> tuple[int, int] | None:
    """Read (width, height) from a Photoshop 8BPS header (26+ bytes)."""
    if len(head) < 22 or not _is_psd(head):
        return None
    # 8BPS header: 4B magic, 2B version, 6B reserved, 2B channels, 4B height, 4B width.
    height, width = struct.unpack(">II", head[14:22])
    return width, height


def check_image_bounds(
    data: bytes, *, allow_oversized_edge: bool = False
) -> tuple[int, int] | None:
    """Check pixel bounds before decode and edge bounds unless the reader resizes."""
    if _is_psd(data):
        dims = _psd_dimensions(data)
        if dims is None:
            raise DetectError("corrupt PSD header")
        width, height = dims
    else:
        probe = data[:512].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
        if probe.startswith(b"<svg") or (probe.startswith(b"<?xml") and b"<svg" in data[:4096].lower()):
            return None
        try:
            Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
            with Image.open(io.BytesIO(data)) as img:
                width, height = img.size
        except Image.DecompressionBombError as exc:
            raise DetectError("image exceeds pixel limit") from exc
        except Exception as exc:
            raise DetectError("image header could not be parsed") from exc

    if width <= 0 or height <= 0:
        raise DetectError("image has non-positive dimensions")
    if not allow_oversized_edge and max(width, height) > MAX_IMAGE_DIM:
        raise DetectError(
            f"image dimension {width}x{height} exceeds {MAX_IMAGE_DIM}px cap"
        )
    if width * height > MAX_IMAGE_PIXELS:
        raise DetectError(
            f"image pixels {width * height} exceed {MAX_IMAGE_PIXELS} cap"
        )
    return width, height


def verify_safe_archive_path(name: str) -> None:
    """Reject absolute paths, drive letters, and '..' traversal segments."""
    if not name or "\x00" in name:
        raise DetectError("archive member has empty or NUL path")
    normalized = name.replace("\\", "/")
    if normalized.startswith("/") or (len(normalized) >= 2 and normalized[1] == ":"):
        raise DetectError(f"archive member uses unsafe absolute path: {name!r}")
    parts = [p for p in normalized.split("/") if p]
    if any(p == ".." for p in parts):
        raise DetectError(f"archive member traverses parent directory: {name!r}")
    clean = posixpath.normpath(normalized)
    if clean.startswith("../") or clean == "..":
        raise DetectError(f"archive member traverses parent directory: {name!r}")
def _is_zip(head: bytes) -> bool:
    """True when the bytes start a zip archive."""
    return head.startswith(b"PK\x03\x04") or head.startswith(b"PK\x05\x06")


def _is_image(head: bytes) -> bool:
    """True when the bytes start a supported raster image or an SVG."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return True
    if head.startswith(b"\xff\xd8\xff"):
        return True
    if head.startswith(b"GIF87a") or head.startswith(b"GIF89a"):
        return True
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return True
    probe = head.lstrip(b"\xef\xbb\xbf \t\r\n")
    lowered = probe[:512].lower()
    if lowered.startswith(b"<svg") or (
        lowered.startswith(b"<?xml") and b"<svg" in lowered
    ):
        return True
    return False


def _is_text(head: bytes) -> bool:
    """True when the bytes look like decodable text rather than a binary."""
    if head.startswith(b"\xef\xbb\xbf"):
        body = head[3:]
    else:
        body = head
    for magic in (b"%PDF", b"PK\x03\x04", b"MZ", b"\x7fELF", b"\x89PNG"):
        if body.startswith(magic):
            return False
    try:
        body.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def detect_kind(filename: str, head: bytes) -> str:
    """Return the source kind for ``filename`` carrying ``head`` bytes.

    ``head`` is the first bytes of the file. The extension picks the expected
    kind and the bytes must confirm it; a mismatch raises :class:`DetectError`.
    """
    ext = _extension(filename)
    kind = _EXTENSION_KINDS.get(ext)
    if kind is None:
        raise DetectError(f"unsupported file extension {ext or '(none)'!r}")
    if ext == ".ai":
        if head.startswith(b"%PDF"):
            return KIND_PDF
        if head.startswith((b"%!PS", b"\xc5\xd0\xd3\xc6")):
            return KIND_TEXT
        raise DetectError("file extension is .ai but the bytes are not PDF or Illustrator PostScript")
    if ext in (".zip", ".key"):
        if not _is_zip(head):
            raise DetectError(
                f"file extension is {ext} but the bytes are not a zip container"
            )
        return KIND_TEXT
    if ext == ".psd":
        if not _is_psd(head):
            raise DetectError("file extension is .psd but the bytes are not a PSD file")
        if len(head) >= 22:
            check_image_bounds(head)
        return KIND_IMAGE
    if kind == KIND_PDF:
        if not head.startswith(b"%PDF"):
            raise DetectError("file extension is .pdf but the bytes are not a PDF")
        return kind
    if kind in _ZIP_KINDS:
        if not _is_zip(head):
            raise DetectError(
                f"file extension is {ext} but the bytes are not a zip container"
            )
        return kind
    if kind == KIND_IMAGE:
        if not _is_image(head):
            raise DetectError(
                f"file extension is {ext} but the bytes are not a supported image"
            )
        return kind
    if not _is_text(head):
        raise DetectError(
            f"file extension is {ext} but the bytes are not readable text"
        )
    return kind


def read_kind(kind: str, filename: str) -> str:
    """Return the reader to use for a stored source of ``kind``.

    A ``text`` source whose name ends in .csv or .tsv goes to the table
    reader (``csv`` / ``tsv``); every other source reads as its stored kind.
    """
    ext = _extension(filename)
    if kind == KIND_IMAGE and ext == ".psd":
        return KIND_PSD
    if kind == KIND_TEXT:
        if ext in _ARCHIVE_TEXT_EXTENSIONS:
            return _ARCHIVE_TEXT_EXTENSIONS[ext]
        return _TABLE_EXTENSIONS.get(ext, kind)
    return kind


def is_xlsx_media_part(name: str) -> bool:
    """Return whether the XLSX reader skips this package part."""
    return name.lower().startswith("xl/media/")


def verify_office_zip(stream: BinaryIO, kind: str) -> None:
    """Check an office container for the expected parts and zip-bomb sizes.

    ``stream`` must be seekable and ``kind`` one of docx/xlsx/pptx. Raises
    :class:`DetectError` when the archive does not hold that kind of document,
    or when it exceeds the expansion limit. XLSX drawing media are excluded
    from the regular limit, and oversized workbooks must pass the bounded
    worksheet validation before admission.
    """
    prefix = _ZIP_MEMBER_PREFIX.get(kind)
    if prefix is None:
        raise DetectError(f"{kind!r} is not a zip-based office kind")
    stream.seek(0)
    try:
        archive = zipfile.ZipFile(stream)
    except zipfile.BadZipFile as exc:
        raise DetectError("file is not a readable zip container") from exc
    with archive:
        names = archive.namelist()
        total_uncompressed = 0
        for info in archive.infolist():
            if kind == KIND_XLSX and is_xlsx_media_part(info.filename):
                continue
            total_uncompressed += info.file_size
    if total_uncompressed > MAX_OFFICE_UNCOMPRESSED_BYTES:
        limit_message = (
            "office file expands to more than "
            f"{MAX_OFFICE_UNCOMPRESSED_BYTES // (1024 * 1024)} MB"
        )
        if kind != KIND_XLSX:
            raise DetectError(limit_message)
        # The reader imports the shared Office limits from this module.
        from brain.read.office import OfficeReadError, validate_xlsx

        stream.seek(0)
        try:
            # Check the worksheets and their styles and strings as well as
            # the package shape and the compaction limits.
            validate_xlsx(stream.read())
        except OfficeReadError as exc:
            raise DetectError(f"{limit_message}: {exc}") from exc
    if not any(name.startswith(prefix) for name in names):
        raise DetectError(
            f"zip container does not hold the {kind} document its extension claims"
        )
    stream.seek(0)
