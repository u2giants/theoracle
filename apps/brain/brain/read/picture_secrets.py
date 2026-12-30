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
import time
from collections.abc import Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import contextmanager, suppress
from contextvars import ContextVar

from PIL import Image, ImageOps

from brain.intake.screen import contains_secret

OCR_TIMEOUT_SECONDS = 60
_WORKERS = 4
_TERMINATE_GRACE_SECONDS = 0.2
# Pages are read together (pdf.py); more checks at once could each run past the time limit.
_checks = threading.BoundedSemaphore(_WORKERS)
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
    """The picture for the local reader: whole (or thumbnail first), then tiles."""
    with Image.open(io.BytesIO(image_bytes)) as image:
        transposed = ImageOps.exif_transpose(image)
        try:
            grey = transposed.convert("L")
        finally:
            if transposed is not image:
                transposed.close()
    try:
        if max(grey.size) < SMALL_EDGE:
            resized = grey.resize((grey.width * 2, grey.height * 2), Image.Resampling.LANCZOS)
            grey.close()
            grey = resized
        if grey.width * grey.height <= WHOLE_PIXELS:
            yield _png(grey)
            return
        thumb = grey.copy()
        try:
            thumb.thumbnail((TILE, TILE), Image.Resampling.LANCZOS)
            yield _png(thumb)
        finally:
            thumb.close()
        for top in _starts(grey.height):
            for left in _starts(grey.width):
                right, bottom = min(left + TILE, grey.width), min(top + TILE, grey.height)
                tile = grey.crop((left, top, right, bottom))
                try:
                    yield _png(tile)
                finally:
                    tile.close()
    finally:
        grey.close()


def _close_iter(it: Iterator[object]) -> None:
    close = getattr(it, "close", None)
    if callable(close):
        close()


def _jobs(image_bytes: bytes) -> Iterator[tuple[bytes, str]]:
    """Yield (png, layout): thumbnail first, then --psm 3 tiles, then --psm 11 tiles."""
    first = _prepare(image_bytes)
    has_tiles = False
    try:
        thumb = next(first, None)
        if thumb is None:
            return
        for layout in _LAYOUTS:
            yield thumb, layout
        del thumb
        for tile in first:
            has_tiles = True
            yield tile, _LAYOUTS[0]
    finally:
        _close_iter(first)
    if not has_tiles:
        return
    for layout in _LAYOUTS[1:]:
        again = _prepare(image_bytes)
        try:
            if next(again, None) is None:  # thumbnail already checked above
                return
            for tile in again:
                yield tile, layout
        finally:
            _close_iter(again)


def _next_job(jobs: Iterator[tuple[bytes, str]]) -> tuple[bytes, str] | None:
    try:
        return next(jobs, None)
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise PictureScreenError("the picture could not be opened for its check") from exc


def _png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG", compress_level=1)
    return out.getvalue()


def _acquire_check(stop: threading.Event | None) -> bool:
    while not _checks.acquire(timeout=0.05):
        if stop is not None and stop.is_set():
            return False
    if stop is not None and stop.is_set():
        _checks.release()
        return False
    return True


def _kill_and_reap(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is None:
        with suppress(OSError):
            proc.kill()
    try:
        proc.communicate(timeout=5)
    except (subprocess.SubprocessError, OSError):
        with suppress(OSError):
            proc.wait()


def _terminate_active(
    active: set[subprocess.Popen[bytes]], lock: threading.Lock
) -> None:
    with lock:
        procs = list(active)
    for proc in procs:
        if proc.poll() is None:
            with suppress(OSError):
                proc.terminate()
    deadline = time.monotonic() + _TERMINATE_GRACE_SECONDS
    for proc in procs:
        if proc.poll() is None:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                with suppress(OSError):
                    proc.kill()


def _local_text(
    png: bytes,
    layout: str,
    *,
    stop: threading.Event | None = None,
    active: set[subprocess.Popen[bytes]] | None = None,
    lock: threading.Lock | None = None,
) -> str:
    if stop is not None and stop.is_set():
        return ""
    if not _acquire_check(stop):
        return ""
    try:
        try:
            proc = subprocess.Popen(
                ["tesseract", "stdin", "stdout", "--psm", layout, "-l", "eng"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env={**os.environ, "OMP_THREAD_LIMIT": "1"},
            )
        except FileNotFoundError as exc:
            raise LocalReaderMissingError(
                "the local picture reader (tesseract) is not installed"
            ) from exc
        except OSError as exc:
            raise PictureScreenError(
                f"local picture check failed ({type(exc).__name__})"
            ) from exc
        if active is not None and lock is not None:
            with lock:
                cancelled = stop is not None and stop.is_set()
                if not cancelled:
                    active.add(proc)
            if cancelled:
                _kill_and_reap(proc)
                return ""
        try:
            stdout, _ = proc.communicate(input=png, timeout=OCR_TIMEOUT_SECONDS)
        except (subprocess.SubprocessError, OSError) as exc:
            _kill_and_reap(proc)
            if stop is not None and stop.is_set():
                return ""
            raise PictureScreenError(
                f"local picture check failed ({type(exc).__name__})"
            ) from exc
        finally:
            if active is not None and lock is not None:
                with lock:
                    active.discard(proc)
            if proc.poll() is None:
                with suppress(OSError):
                    proc.kill()
            with suppress(OSError):
                proc.wait()
        if stop is not None and stop.is_set():
            return ""
        if proc.returncode != 0:
            raise PictureScreenError(f"local picture check failed (exit {proc.returncode})")
        return stdout.decode("utf-8", "ignore")
    finally:
        _checks.release()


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
    jobs = _jobs(image_bytes)
    stop = threading.Event()
    lock = threading.Lock()
    active: set[subprocess.Popen[bytes]] = set()
    pending: set[Future[str]] = set()
    pool = ThreadPoolExecutor(_WORKERS)
    exhausted = False
    try:
        while len(pending) < _WORKERS and not exhausted:
            job = _next_job(jobs)
            if job is None:
                exhausted = True
                break
            png, layout = job
            pending.add(
                pool.submit(_local_text, png, layout, stop=stop, active=active, lock=lock)
            )
        # A later credential requires withholding the file even if a tile failed.
        first_error: PictureScreenError | None = None
        while pending:
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for fut in done:
                try:
                    text = fut.result()
                except PictureScreenError as exc:
                    if first_error is None:
                        first_error = exc
                    continue
                if _shows_credential(text):
                    raise PictureSecretError("the picture shows a credential")
            while len(pending) < _WORKERS and not exhausted:
                job = _next_job(jobs)
                if job is None:
                    exhausted = True
                    break
                png, layout = job
                pending.add(
                    pool.submit(
                        _local_text, png, layout, stop=stop, active=active, lock=lock
                    )
                )
        if first_error is not None:
            raise first_error
    finally:
        stop.set()
        _close_iter(jobs)
        _terminate_active(active, lock)
        for fut in pending:
            fut.cancel()
        pool.shutdown(wait=True, cancel_futures=True)


__all__ = [
    "LocalReaderMissingError",
    "PictureScreenError",
    "PictureSecretError",
    "check_picture",
    "screen_pictures",
]
