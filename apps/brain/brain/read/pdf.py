"""PDF reading: pypdfium2 text per page, vision for low-text or drawn pages.

A page goes to the vision model (``prompts/read_visual.md``), rendered as a
150 dpi PNG, when it has fewer than 200 characters of native text **or** when
images and vector drawings cover more than ``PAGE_VISION_MIN_GRAPHIC_SHARE``
of its area (repair plan A6: a diagram on a text page is read too). The
vision output is appended to the page's own text, never substituted for it,
and the chunk locator then carries ``visual: true``.
"""

from __future__ import annotations

import io
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from typing import Any, NamedTuple

import pypdfium2 as pdfium
from PIL import Image

from brain.read.chunk import Chunk, window_chunks
from brain.read.pdfium_lock import pdfium_lock
from brain.read.picture_secrets import PictureSecretError
from brain.read.vision import (
    VisionError,
    build_visual_text,
    note_unreadable,
    start_read_notes,
    visual_read,
)

PAGE_VISION_MIN_CHARS = 200
# Share of the page area that images and vector drawings must cover before a
# page that already has enough text is also sent to the vision reader.
PAGE_VISION_MIN_GRAPHIC_SHARE = 0.15
# A drawn rule or underline is a path too; anything thinner than this in
# either direction (points) is decoration, not a diagram.
GRAPHIC_MIN_SIDE_POINTS = 4.0
GRAPHIC_OBJECT_TYPES = (
    pdfium.raw.FPDF_PAGEOBJ_IMAGE,
    pdfium.raw.FPDF_PAGEOBJ_PATH,
    pdfium.raw.FPDF_PAGEOBJ_SHADING,
)
RENDER_DPI = 150
MAX_PDF_PAGES = 200
# Each page waits a minute or more for its half-price batch answer (#2047).
PAGES_TOGETHER = 8
MAX_RENDER_DIM = 12_000
MAX_RENDER_PIXELS = 50_000_000
# Keep whitespace controls used for line and paragraph breaks.
_NATIVE_CONTROL_CHARS = dict.fromkeys(
    code
    for code in (*range(0x20), *range(0x7F, 0xA0))
    if not chr(code).isspace()
)


class PdfReadError(ValueError):
    """Raised when a PDF cannot be opened or read."""


def _clean_native_text(raw: str) -> str:
    native = raw.translate(_NATIVE_CONTROL_CHARS)
    # A malformed character map can emit mostly control codes, whitespace,
    # and a few readable characters. Let vision supply the page's text.
    if len(raw) - len(native) > sum(not char.isspace() for char in native) and (
        sum(char.isalnum() for char in native) < PAGE_VISION_MIN_CHARS
    ):
        return ""
    return native


def _render_page_png(page: pdfium.PdfPage) -> bytes:
    """Render one PDF page to PNG bytes at 150 dpi, less for a giant page.

    Large-format artwork is drawn smaller so its bitmap stays within the same
    size and pixel limits as an uploaded image.
    """
    width, height = page.get_size()
    scale = min(
        RENDER_DPI / 72.0,
        MAX_RENDER_DIM / max(width, height, 1.0),
        (MAX_RENDER_PIXELS / max(width * height, 1.0)) ** 0.5,
    )
    bitmap = page.render(scale=scale)
    try:
        image: Image.Image = bitmap.to_pil()
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return buffer.getvalue()
    finally:
        bitmap.close()


def graphic_share(page: pdfium.PdfPage) -> float:
    """Return the share of the page covered by images and vector drawings.

    Sums the bounding boxes of image, path and shading objects, each clipped
    to the page, and caps the result at 1.0. Overlapping objects are counted
    more than once, which only errs toward reading a page that has drawings.
    """
    width, height = page.get_size()
    page_area = float(width) * float(height)
    if page_area <= 0:
        return 0.0
    covered = 0.0
    for obj in page.get_objects(filter=GRAPHIC_OBJECT_TYPES):
        left, bottom, right, top = obj.get_bounds()
        box_width = min(right, float(width)) - max(left, 0.0)
        box_height = min(top, float(height)) - max(bottom, 0.0)
        if box_width < GRAPHIC_MIN_SIDE_POINTS or box_height < GRAPHIC_MIN_SIDE_POINTS:
            continue
        covered += box_width * box_height
    return min(covered / page_area, 1.0)


def _new_lines(vision_text: str, native: str) -> str:
    """Drop vision lines that only repeat the page's own text."""
    have = {" ".join(line.split()).casefold() for line in native.splitlines()}
    kept = [
        line
        for line in vision_text.splitlines()
        if line.strip() and " ".join(line.split()).casefold() not in have
    ]
    return "\n".join(kept)


def _read_mixed_page(
    png: bytes,
    native: str,
    locator: dict[str, object],
    usage: dict[str, int] | None,
) -> str:
    """Read a page that has real text and a diagram: text first, then vision.

    The native text is always kept. If the vision reader fails, the page still
    reads as its text and the gap is recorded as an unreadable region rather
    than failing a document whose text is fine.
    """
    try:
        visual = visual_read(
            png, "image/png", usage=usage, locator=dict(locator), optional=True
        )
    except VisionError as exc:
        note_unreadable(
            dict(locator),
            f"A picture or drawing on this page could not be read ({exc}).",
        )
        return native
    locator["visual"] = True
    described = dict(visual)
    described["page_text"] = _new_lines(str(visual.get("page_text") or ""), native)
    return build_visual_text(described, native)


class _PictureRead(NamedTuple):
    """One page's text, with what its own thread counted and noted."""

    text: str
    locator: dict[str, object]
    usage: dict[str, int]
    notes: list[dict[str, Any]]


class _Page(NamedTuple):
    number: int
    native: str
    png: bytes | None
    needs_vision: bool


def _read_picture_page(page: _Page) -> _PictureRead:
    """Read one page's picture. Runs in its own thread and context."""
    assert page.png is not None
    notes = start_read_notes()
    usage: dict[str, int] = {}
    locator: dict[str, object] = {"page": page.number}
    if page.needs_vision:
        visual = visual_read(page.png, "image/png", usage=usage, locator=dict(locator))
        text = build_visual_text(visual, page.native)
        locator["visual"] = True
    else:
        text = _read_mixed_page(page.png, page.native, locator, usage)
    return _PictureRead(text, locator, usage, notes)


def _read_pages(pages: list[_Page], usage: dict[str, int] | None) -> list[Chunk]:
    """Read these pages' pictures at the same time; chunks stay in page order."""
    with ThreadPoolExecutor(max_workers=PAGES_TOGETHER, thread_name_prefix="pdf-page") as pool:
        # A copied context keeps the password check and the job's pricing tier.
        reads = [
            pool.submit(copy_context().run, _read_picture_page, page)
            if page.png is not None
            else None
            for page in pages
        ]
    chunks: list[Chunk] = []
    failure: Exception | None = None
    for page, read in zip(pages, reads, strict=True):
        if read is None:
            chunks.extend(window_chunks(page.native, {"page": page.number}))
            continue
        try:
            done = read.result()
        except PictureSecretError:
            raise  # withholds the whole file, whatever else went wrong
        except Exception as exc:  # noqa: BLE001 - raised below, once every page is seen
            failure = failure or exc
            continue
        for note in done.notes:
            note_unreadable(note["locator"], note["note"])
        if usage is not None:
            for key, count in done.usage.items():
                usage[key] = usage.get(key, 0) + count
        chunks.extend(window_chunks(done.text, done.locator))
    if failure is not None:
        raise failure
    return chunks


def read_pdf(
    data: bytes, usage: dict[str, int] | None = None, *, page_vision: bool = True
) -> list[Chunk]:
    """Read every page of ``data`` into chunks with page locators.

    ``page_vision=False`` keeps native page text only (C3: ClickUp image
    reading is off by owner ruling, so scanned pages are not vision-read).
    """
    try:
        with pdfium_lock:
            document = pdfium.PdfDocument(data)
    except Exception as exc:
        msg = str(exc).lower()
        if "password" in msg or "encrypt" in msg:
            raise PdfReadError("encrypted PDF requires a password and cannot be read") from exc
        if b"/Encrypt" in data[:65536]:
            raise PdfReadError("encrypted PDF cannot be read") from exc
        raise PdfReadError("PDF could not be opened") from exc
    chunks: list[Chunk] = []
    waiting: list[_Page] = []
    try:
        with pdfium_lock:
            total_pages = len(document)
        if total_pages > MAX_PDF_PAGES:
            raise PdfReadError(
                f"PDF exceeds page limit ({total_pages} > {MAX_PDF_PAGES})"
            )
        for page_number in range(total_pages):
            with pdfium_lock:
                page = document[page_number]
                try:
                    textpage = page.get_textpage()
                    try:
                        native = _clean_native_text(textpage.get_text_range())
                    finally:
                        textpage.close()
                    needs_vision = len(native.strip()) < PAGE_VISION_MIN_CHARS
                    has_diagram = not needs_vision and (
                        graphic_share(page) > PAGE_VISION_MIN_GRAPHIC_SHARE
                    )
                    png = (
                        _render_page_png(page)
                        if page_vision and (needs_vision or has_diagram)
                        else None
                    )
                finally:
                    page.close()
            if not page_vision and (needs_vision or has_diagram):
                # C3: a visible capture gap, never a silent drop.
                note_unreadable(
                    {"page": page_number + 1},
                    "page image not read: ClickUp image reading is off"
                    + (" (scanned or low-text page)" if needs_vision else " (diagram)"),
                )
            waiting.append(_Page(page_number + 1, native, png, needs_vision))
            if sum(page.png is not None for page in waiting) == PAGES_TOGETHER:
                chunks.extend(_read_pages(waiting, usage))
                waiting = []
        chunks.extend(_read_pages(waiting, usage))
    except (PdfReadError, VisionError, PictureSecretError):
        raise
    except Exception as exc:
        raise PdfReadError("PDF text extraction failed") from exc
    finally:
        with pdfium_lock:
            document.close()
    return chunks


def passage_windows(anchor: int, previous: int) -> tuple[int, ...]:
    """Indices of one relation window ending at passage ``anchor`` (plan E1).

    A window is the passage plus the ``previous`` passages before it, in
    full. ``read_pdf`` chunks per page, so a window may span a page break —
    a relation's ends and its quote may come from either side of it.
    """
    return tuple(range(max(0, anchor - previous), anchor + 1))
