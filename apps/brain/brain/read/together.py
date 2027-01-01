"""Read several pictures of one file at the same time (#2047).

Each picture is its own half-price batch and waits a minute or more for its
answer, so a file's pictures wait together instead of one after another.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from typing import Any

import httpx

from brain.llm import is_non_retryable_exception
from brain.read.picture_secrets import PictureSecretError
from brain.read.vision import (
    VisionError,
    VisionScreenError,
    collect_read_notes,
    note_unreadable,
)

PICTURES_TOGETHER = 8

Reading = dict[str, Any]


def read_together(
    calls: Sequence[Callable[..., Reading]], usage: dict[str, int] | None
) -> list[Reading | Exception]:
    """Run ``visual_read`` calls together; answers come back in their own order.

    A retryable transcription failure gets one individual retry. The caller
    receives any remaining transcription error alongside the other answers.
    A credential or incomplete security check fails the read.
    """

    def run(call: Callable[..., Reading]) -> tuple[Reading, dict[str, int], list[dict[str, Any]]]:
        # Own counts and notes: threads adding to shared ones would lose some.
        counts: dict[str, int] = {}
        with collect_read_notes() as notes:
            return call(usage=counts), counts, notes

    with ThreadPoolExecutor(PICTURES_TOGETHER, thread_name_prefix="read-picture") as pool:
        # A copied context keeps the password check and the job's pricing tier.
        futures = [pool.submit(copy_context().run, run, call) for call in calls]
    errors = [future.exception() for future in futures]
    for error in errors:
        if isinstance(error, PictureSecretError):
            raise error
    for error in errors:
        if isinstance(error, VisionScreenError):
            raise error
    results: list[Reading | Exception] = []
    for call, future, error in zip(calls, futures, errors, strict=True):
        try:
            if isinstance(error, (VisionError, httpx.HTTPError)) and not (
                is_non_retryable_exception(error)
            ):
                reading, counts, notes = copy_context().run(run, call)
            else:
                reading, counts, notes = future.result()
        except (PictureSecretError, VisionScreenError):
            raise
        except Exception as exc:  # noqa: BLE001 - handed to the caller, never dropped
            results.append(exc)
            continue
        for note in notes:
            note_unreadable(note["locator"], note["note"])
        if usage is not None:
            for key, count in counts.items():
                usage[key] = usage.get(key, 0) + count
        results.append(reading)
    return results
