"""A cleaned copy of the service log that outlives a release (#2601).

Docker deletes a container's own log with the container, so every release lost
it. This copy lives on a volume for seven days and is read with
``GET /logs`` (``brain/api/logs.py``).

A log line can carry error text, and error text can quote a document, a
database row or an address. So a value is kept only when its shape shows what
it is: a number, an id, or a code word. All other text is left out. Our own
wording is kept because a test proves it is fixed; a library's is not kept.
"""

from __future__ import annotations

import json
import logging
import re
import traceback
from collections import deque
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import Any

FILE_NAME = "brain.log"
OLD_FILES = 6  # With today's, seven days.
# The server's disk is shared with every other app. A day past this keeps no more.
MAX_DAY_BYTES = 500_000_000
LEFT_OUT = "<left out>"
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
_TIME_LENGTH = len("2026-01-01T00:00:00Z")

_SAFE_TEXT = re.compile(
    r"[a-z][a-z0-9_]{0,59}"  # a code word: read_source, timeout
    # An id, model or date: lowercase with a digit. A dot needs a digit after it, so no file name.
    r"|(?=[^0-9]*[0-9])(?:[a-z0-9_:/-]|\.(?=[0-9])){1,100}"
    r"|PASS|FAIL"
)


def _is_error_type(name: str) -> bool:
    """Whether a loaded error type has this name: ReadTimeout, but no company or person."""
    todo: list[type[BaseException]] = [BaseException]
    while todo:
        kind = todo.pop()
        if kind.__name__ == name:
            return True
        todo += kind.__subclasses__()
    return False


def _safe_error(exc: BaseException) -> str:
    """The error's type and code, never its message."""
    code = getattr(exc, "sqlstate", None) or getattr(
        getattr(exc, "response", None), "status_code", None
    )
    return f"{type(exc).__name__}({code})" if code else type(exc).__name__


def safe_value(value: Any) -> Any:
    """``value`` when its shape shows it is not free text, else ``LEFT_OUT``."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, BaseException):
        return _safe_error(value)
    if isinstance(value, Mapping):
        return {str(safe_value(k)): safe_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return f"[{len(value)} items]"
    if isinstance(value, str):
        if value.startswith("{"):
            try:
                return json.dumps(safe_value(json.loads(value)))
            except ValueError:
                return LEFT_OUT
        if _SAFE_TEXT.fullmatch(value) or (value.isidentifier() and _is_error_type(value)):
            return value
    return LEFT_OUT


def _ours(record: logging.LogRecord) -> bool:
    """Written by this service; ``__main__`` is its start-up."""
    return record.name.startswith("brain") or record.name == "__main__"


class _SafeFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        """One line: time, level, module, wording, and where an error happened."""
        args = record.args or ()
        safe: Any = (
            {k: safe_value(v) for k, v in args.items()}
            if isinstance(args, Mapping)
            else tuple(safe_value(a) for a in args)
        )
        if not _ours(record):
            text = f"library message at {record.filename}:{record.lineno} {safe or ''}"
        else:
            text = str(record.msg)
            if args:
                try:
                    text = text % safe
                except (TypeError, ValueError, KeyError):
                    pass  # A number was expected and left out: the wording still tells.
        if record.exc_info and record.exc_info[1] is not None:
            exc = record.exc_info[1]
            frames = traceback.extract_tb(exc.__traceback__)[-5:]
            where = " < ".join(f"{Path(f.filename).name}:{f.lineno}" for f in reversed(frames))
            text += f" | {_safe_error(exc)} at {where}"
        stamp = datetime.fromtimestamp(record.created, UTC).strftime(TIME_FORMAT)
        return f"{stamp} {record.levelname} {record.name} {' '.join(text.split())}"


def _wanted(record: logging.LogRecord) -> bool:
    """Our own lines, and warnings from libraries, failed web requests included."""
    return _ours(record) or record.levelno >= logging.WARNING


class KeptLog(TimedRotatingFileHandler):
    """One file a day (UTC) beside today's; older ones are deleted."""

    def __init__(self, folder: str) -> None:
        Path(folder).mkdir(parents=True, exist_ok=True)
        super().__init__(
            Path(folder) / FILE_NAME,
            when="midnight",
            backupCount=OLD_FILES,
            encoding="utf-8",
            utc=True,
        )
        self.setFormatter(_SafeFormatter())
        self.addFilter(_wanted)
        self._full = False

    def doRollover(self) -> None:
        super().doRollover()
        self._full = False

    def emit(self, record: logging.LogRecord) -> None:
        try:  # ``tell`` writes what is waiting, so it raises on a full disk.
            full = (
                self.stream is not None
                and self.stream.tell() > MAX_DAY_BYTES
                and not self.shouldRollover(record)
            )
        except (OSError, ValueError):
            self.handleError(record)
            return
        if full:
            if self._full:
                return
            self._full = True
            record = logging.LogRecord(
                __name__, logging.WARNING, __file__, 0,
                "kept log is full; nothing more is kept until midnight UTC", None, None,
            )
        super().emit(record)


def start(folder: str | None) -> None:
    """Keep the log in ``folder``. A storage fault never stops the service."""
    if not folder:
        return
    try:
        logging.getLogger().addHandler(KeptLog(folder))
    except OSError as exc:
        logging.getLogger(__name__).warning("kept log not started: %s", type(exc).__name__)


def _lines(folder: str, since: datetime) -> Iterator[str]:
    """Kept lines, oldest first, from the day of ``since`` on."""
    first_day = f"{since.astimezone(UTC):%Y-%m-%d}"
    old = sorted(p for p in Path(folder).glob(f"{FILE_NAME}.*") if p.suffix[1:] >= first_day)
    for path in (*old, Path(folder) / FILE_NAME):
        try:
            with path.open(encoding="utf-8", errors="replace") as file:
                yield from file
        except FileNotFoundError:
            continue


def read(
    folder: str, *, since: datetime, until: datetime, contains: str, limit: int
) -> dict[str, Any]:
    """How many kept lines match, and the last ``limit`` of them."""
    start_at = since.astimezone(UTC).strftime(TIME_FORMAT)
    end_at = until.astimezone(UTC).strftime(TIME_FORMAT)
    matched = 0
    last: deque[str] = deque(maxlen=limit)
    for line in _lines(folder, since):
        if start_at <= line[:_TIME_LENGTH] <= end_at and contains in line:
            matched += 1
            last.append(line.rstrip("\n"))
    return {"matched": matched, "lines": list(last)}
