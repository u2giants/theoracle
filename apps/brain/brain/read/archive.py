"""Bounded ZIP archive and design-file (PSD / AI / Keynote) readers (#768 Step 5).

Safety bounds enforced before extraction:
- ZIP: <= 100 members, <= 50 MB total uncompressed, compression ratio <= 50x,
  no path traversal, no symlinks, no nested ZIP archives.
- PSD: validates 8BPS header and pixel/dimension caps before preview render.
- AI: routes PDF-backed Illustrator files through ``read_pdf`` and records an
  explicit limitation chunk + unreadable note for pure PostScript files.
- Keynote: validates ZIP safety first, transcribes embedded preview images with
  explicit visual anchors when present, or records a clear limitation chunk.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import PurePosixPath
from typing import Any

from PIL import Image

from brain.read.chunk import Chunk, window_chunks
from brain.read.detect import (
    KIND_IMAGE,
    KIND_PDF,
    KIND_PSD,
    MAX_ARCHIVE_MEMBERS,
    MAX_ARCHIVE_RATIO,
    MAX_ARCHIVE_UNCOMPRESSED_BYTES,
    check_image_bounds,
    detect_kind,
    read_kind,
    verify_safe_archive_path,
)
from brain.read.vision import (
    VisionError,
    VisionScreenError,
    build_visual_text,
    note_unreadable,
    visual_read,
)


class ArchiveReadError(ValueError):
    """Raised when an archive or design container violates safety bounds."""


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0o170000
    return mode == 0o120000


def ensure_visual_anchor(locator: dict[str, Any]) -> dict[str, Any]:
    """Verify every visual-derived chunk retains a concrete location anchor."""
    if locator.get("visual") and not any(
        locator.get(k) for k in ("page", "image", "archive_member", "format", "timestamp")
    ):
        raise ArchiveReadError("visual evidence chunk is missing an explicit anchor locator")
    return locator


def _validate_zip_container(
    data: bytes,
    *,
    allow_nested_extensions: bool = False,
) -> list[zipfile.ZipInfo]:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ArchiveReadError("file is not a valid zip archive") from exc

    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ARCHIVE_MEMBERS:
            raise ArchiveReadError(
                f"archive has too many members ({len(infos)} > {MAX_ARCHIVE_MEMBERS})"
            )
        declared_total = 0
        for info in infos:
            verify_safe_archive_path(info.filename)
            if _is_symlink(info):
                raise ArchiveReadError(
                    f"archive contains forbidden symlink member: {info.filename!r}"
                )
            if not allow_nested_extensions and info.filename.lower().endswith(".zip"):
                raise ArchiveReadError(
                    f"archive contains forbidden nested zip: {info.filename!r}"
                )
            if info.flag_bits & 0x1:
                raise ArchiveReadError(
                    f"archive member is encrypted: {info.filename!r}"
                )
            declared_total += max(0, info.file_size)
            if declared_total > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                raise ArchiveReadError("archive exceeds uncompressed size limit")
            if info.file_size > 1_000_000 and info.compress_size > 0:
                if (info.file_size / info.compress_size) > MAX_ARCHIVE_RATIO:
                    raise ArchiveReadError(
                        f"archive member exceeds compression ratio limit: {info.filename!r}"
                    )
        return infos


def read_zip_archive(
    data: bytes, usage: dict[str, int] | None = None, *, page_vision: bool = True
) -> list[Chunk]:
    """Safely extract and read supported documents inside a ZIP archive."""
    from brain.read.pipeline import read_chunks  # noqa: PLC0415

    infos = _validate_zip_container(data, allow_nested_extensions=False)
    chunks: list[Chunk] = []
    actual_total = 0
    skipped_visual = False

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for info in infos:
            if info.is_dir():
                continue
            member_name = info.filename
            # Decompress bounded chunk by chunk so declared size lies are caught.
            buf = io.BytesIO()
            with archive.open(info, "r") as fp:
                while True:
                    piece = fp.read(65536)
                    if not piece:
                        break
                    actual_total += len(piece)
                    if actual_total > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                        raise ArchiveReadError("archive exceeds actual uncompressed byte limit")
                    buf.write(piece)
            member_bytes = buf.getvalue()
            if not member_bytes:
                continue
            basename = PurePosixPath(member_name.replace("\\", "/")).name
            if not basename or basename.startswith("."):
                continue
            try:
                base_kind = detect_kind(basename, member_bytes[:4096])
            except ValueError as exc:
                note_unreadable(
                    {"archive_member": member_name},
                    f"Skipped unsupported archive member {member_name}: {exc}",
                )
                continue
            effective_kind = read_kind(base_kind, basename)
            if effective_kind == "zip":
                raise ArchiveReadError(f"nested zip member rejected: {member_name!r}")
            if not page_vision and effective_kind in (KIND_IMAGE, KIND_PSD):
                # Image reading is off for this source; its pictures wait too.
                skipped_visual = True
                continue
            inner = read_chunks(effective_kind, member_bytes, usage=usage, page_vision=page_vision)
            if effective_kind == KIND_PDF and not page_vision and not inner:
                skipped_visual = True
            for chunk in inner:
                loc = ensure_visual_anchor({"archive_member": member_name, **chunk.locator})
                chunks.append(
                    Chunk(
                        text=chunk.text,
                        locator=loc,
                        token_count=chunk.token_count,
                    )
                )

    if not chunks and not skipped_visual:
        note_unreadable(
            {"archive": True},
            "ZIP archive contained no supported readable documents.",
        )
        chunks.extend(
            window_chunks(
                "ZIP archive contained no supported readable documents.",
                {"archive": True, "limitation": True},
            )
        )
    return chunks


def read_psd(
    data: bytes, usage: dict[str, int] | None = None
) -> list[Chunk]:
    """Read a Photoshop PSD composite preview safely within dimension bounds."""
    width, height = check_image_bounds(data) or (0, 0)
    try:
        Image.MAX_IMAGE_PIXELS = 50_000_000
        with Image.open(io.BytesIO(data)) as img:
            rgb = img.convert("RGB")
            out = io.BytesIO()
            rgb.save(out, format="PNG")
            png_bytes = out.getvalue()
        visual = visual_read(
            png_bytes,
            "image/png",
            usage=usage,
            locator={"format": "psd", "image": True},
        )
        loc = ensure_visual_anchor(
            {"format": "psd", "image": True, "visual": True, "size": f"{width}x{height}"}
        )
        text = build_visual_text(visual)
        if text:
            return window_chunks(text, loc)
    except VisionScreenError:
        raise
    except (OSError, ValueError, VisionError) as exc:
        note_unreadable(
            {"format": "psd"},
            f"PSD ({width}x{height}) preview could not be transcribed: {exc}",
        )
    return window_chunks(
        f"Adobe Photoshop file ({width}x{height}px) has no readable flattened preview; visual design layers are unread.",
        {"format": "psd", "limitation": True},
    )


def read_ai_postscript(data: bytes) -> list[Chunk]:
    """Handle Adobe Illustrator files that lack a PDF compatibility stream."""
    if data.startswith(b"%PDF"):
        from brain.read.pdf import read_pdf  # noqa: PLC0415

        return read_pdf(data)
    note_unreadable(
        {"format": "ai"},
        "Illustrator file was saved without PDF compatibility; layer artwork cannot be rendered.",
    )
    return window_chunks(
        "Adobe Illustrator (.ai) file lacks embedded PDF stream; graphic artwork is unreadable.",
        {"format": "ai", "limitation": True},
    )


def read_keynote(
    data: bytes, usage: dict[str, int] | None = None
) -> list[Chunk]:
    """Inspect Apple Keynote (.key) ZIP packages safely and transcribe preview images."""
    infos = _validate_zip_container(data, allow_nested_extensions=False)
    preview_candidates = [
        info.filename
        for info in infos
        if info.filename.lower().endswith(("preview.jpg", "preview.jpeg", "preview.png", "thumbnail.jpg"))
    ]
    chunks: list[Chunk] = []
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for name in preview_candidates[:5]:
            img_bytes = archive.read(name)
            try:
                check_image_bounds(img_bytes)
                media_type = "image/png" if name.lower().endswith(".png") else "image/jpeg"
                visual = visual_read(
                    img_bytes,
                    media_type,
                    usage=usage,
                    locator={"format": "keynote", "archive_member": name},
                )
                text = build_visual_text(visual)
                if text:
                    loc = ensure_visual_anchor(
                        {"format": "keynote", "archive_member": name, "visual": True}
                    )
                    chunks.extend(window_chunks(text, loc))
            except VisionScreenError:
                raise
            except (OSError, ValueError, VisionError) as exc:
                note_unreadable(
                    {"format": "keynote", "archive_member": name},
                    f"Keynote preview {name} could not be transcribed: {exc}",
                )
    if not chunks:
        note_unreadable(
            {"format": "keynote"},
            "Apple Keynote (.key) package contains proprietary slide archives without extractable preview text.",
        )
        chunks.extend(
            window_chunks(
                "Apple Keynote (.key) file contains no extractable text or readable slide preview.",
                {"format": "keynote", "limitation": True},
            )
        )
    return chunks
