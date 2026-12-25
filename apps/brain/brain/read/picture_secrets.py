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
from contextlib import contextmanager
from contextvars import ContextVar

from PIL import Image, ImageOps

from brain.intake.screen import contains_secret

OCR_TIMEOUT_SECONDS = 60
# Pages are read together (pdf.py); more checks at once could each run past the time limit.
_checks = threading.BoundedSemaphore(4)
SMALL_EDGE = 2000  # screenshots are ~96 dpi; doubled, their small print is legible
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


def _prepare(image_bytes: bytes) -> bytes:
    with Image.open(io.BytesIO(image_bytes)) as image:
        grey = ImageOps.exif_transpose(image).convert("L")
    if max(grey.size) < SMALL_EDGE:
        grey = grey.resize((grey.width * 2, grey.height * 2), Image.Resampling.LANCZOS)
    out = io.BytesIO()
    grey.save(out, format="PNG")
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
        png = _prepare(image_bytes)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise PictureScreenError("the picture could not be opened for its check") from exc
    for layout in _LAYOUTS:
        if _shows_credential(_local_text(png, layout)):
            raise PictureSecretError("the picture shows a credential")


__all__ = [
    "LocalReaderMissingError",
    "PictureScreenError",
    "PictureSecretError",
    "check_picture",
    "screen_pictures",
]
