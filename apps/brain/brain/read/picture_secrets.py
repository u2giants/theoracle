"""Look for credentials in a picture before any provider sees it (#2047).

Text files are screened before they are stored. A picture's text is unknown
until something reads it, so a local reader (Tesseract, installed in the image)
reads it first, on this machine. Only mail and Teams files are screened: they
are the ones ``pipeline`` withholds for a credential.
"""

from __future__ import annotations

import io
import os
import re
import subprocess
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from itertools import product

from PIL import Image, ImageOps

from brain.intake.screen import contains_secret

OCR_TIMEOUT_SECONDS = 60
# Pages are read together (pdf.py); more checks at once could each run past the time limit.
_checks = threading.BoundedSemaphore(4)
SMALL_EDGE = 2000  # screenshots are ~96 dpi; doubled, their small print is legible
# The reader can need minutes for one very large picture, so that is read whole at tile
# size (large print) and in tiles at full size (small print). The overlap holds a line.
WHOLE_PIXELS = 9_000_000  # a doubled screenshot fits
TILE = 2600
TILE_OVERLAP = 600
# Block layout first, then scattered text (dialogs, sticky notes).
_LAYOUTS = ("3", "11")

# The local reader puts stray spaces and brackets inside long keys, which hides
# them from the normal pattern. Unlike words, a key's pieces are long and hold digits.
_SPACED_KEY = re.compile(
    r"\b(?:(?:sk|rk|pk|gh[pousr]|xox[abpr]) ?[-_] ?|AKIA ?|eyJ)((?:[\w\[\]|-] ?){16,})"
)
_KEY_PIECE_CHARS = 7

_active: ContextVar[bool] = ContextVar("screen_pictures", default=False)


class PictureSecretError(RuntimeError):
    """The picture shows a credential: withhold the whole file."""


class PictureScreenError(RuntimeError):
    """This one picture could not be checked, so it must not leave this machine."""


class LocalReaderMissingError(RuntimeError):
    """Nothing can be checked: fail the read rather than skip every picture."""


@contextmanager
def screen_pictures(enabled: bool = True) -> Iterator[None]:
    """Screen every picture sent to a provider inside this block."""
    token = _active.set(enabled)
    try:
        yield
    finally:
        _active.reset(token)


def _starts(length: int) -> list[int]:
    """Where the tiles along one side begin; the last one ends at the edge."""
    if length <= TILE:
        return [0]
    return [*range(0, length - TILE, TILE - TILE_OVERLAP), length - TILE]


def _prepare(image_bytes: bytes) -> Iterator[bytes]:
    """The picture for the local reader: whole, and a large one in tiles as well."""
    with Image.open(io.BytesIO(image_bytes)) as image:
        grey = ImageOps.exif_transpose(image).convert("L")
    if max(grey.size) < SMALL_EDGE:
        grey = grey.resize((grey.width * 2, grey.height * 2), Image.Resampling.LANCZOS)
    if grey.width * grey.height <= WHOLE_PIXELS:
        yield _png(grey)
        return
    for top in _starts(grey.height):
        for left in _starts(grey.width):
            right, bottom = min(left + TILE, grey.width), min(top + TILE, grey.height)
            yield _png(grey.crop((left, top, right, bottom)))
    grey.thumbnail((TILE, TILE), Image.Resampling.LANCZOS)
    yield _png(grey)


def _png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def _local_text(png: bytes, layout: str) -> str:
    try:
        with _checks:
            done = subprocess.run(
                ["tesseract", "stdin", "stdout", "--psm", layout, "-l", "eng"],
                input=png,
                capture_output=True,
                timeout=OCR_TIMEOUT_SECONDS,
                env={**os.environ, "OMP_THREAD_LIMIT": "1"},
                check=True,
            )
    except FileNotFoundError as exc:
        raise LocalReaderMissingError(
            "the local picture reader (tesseract) is not installed"
        ) from exc
    except (subprocess.SubprocessError, OSError) as exc:
        raise PictureScreenError(f"local picture check failed ({type(exc).__name__})") from exc
    return done.stdout.decode("utf-8", "ignore")


def _shows_credential(text: str) -> bool:
    if contains_secret(text, None):
        return True
    for body in _SPACED_KEY.findall(text):
        pieces = body.split()
        long_pieces = sum(map(len, pieces)) >= _KEY_PIECE_CHARS * len(pieces)
        if long_pieces and any(ch.isdigit() for ch in body):
            return True
    return False


def check_picture(image_bytes: bytes) -> None:
    """Raise when a screened picture shows a credential or cannot be checked."""
    if not _active.get():
        return
    try:
        pngs = list(_prepare(image_bytes))
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise PictureScreenError("the picture could not be opened for its check") from exc
    # In parallel, up to the limit of _checks; the first bad answer is raised.
    with ThreadPoolExecutor(4) as pool:
        texts = pool.map(lambda job: _local_text(*job), product(pngs, _LAYOUTS))
        if any(map(_shows_credential, texts)):
            pool.shutdown(cancel_futures=True)
            raise PictureSecretError("the picture shows a credential")


__all__ = [
    "LocalReaderMissingError",
    "PictureScreenError",
    "PictureSecretError",
    "check_picture",
    "screen_pictures",
]
