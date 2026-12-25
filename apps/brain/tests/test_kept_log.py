"""The log copy that outlives a release keeps no private text (#2601)."""

from __future__ import annotations

import ast
import hashlib
import json
import logging
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from brain import kept_log

UUID = "6f1c0a52-1d3e-4b7a-9c55-0a1b2c3d4e5f"


@pytest.fixture
def log(tmp_path: Path) -> Iterator[logging.Logger]:
    logger = logging.getLogger("brain.test_kept_log")
    logger.setLevel(logging.INFO)
    handler = kept_log.KeptLog(str(tmp_path))
    logger.addHandler(handler)
    yield logger
    logger.removeHandler(handler)
    handler.close()


def _text(folder: Path) -> str:
    return (folder / kept_log.FILE_NAME).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "value",
    [
        "The royalty is 12 percent",
        "someone@example.com",
        "Maria",
        "Maria Lopez",
        "McDonald",
        "ACME",
        "contract-2026.pdf",
        "royalty terms",
        "https://example.com/users/someone@example.com?name=Maria",
        '{"broken": ',
        httpx.URL("https://example.com/users/maria"),
        b"bytes",
    ],
)
def test_free_text_is_left_out(value: object) -> None:
    assert kept_log.safe_value(value) == kept_log.LEFT_OUT


@pytest.mark.parametrize(
    "value",
    [12, 0.5, True, None, UUID, "relations_messages", "openai/gpt-5.6-luna",
     "ReadTimeout", "HTTPStatusError", "PASS", "2026-12-25"],
)
def test_numbers_ids_and_code_words_are_kept(value: object) -> None:
    assert kept_log.safe_value(value) == value


def test_containers_are_cleaned_inside() -> None:
    assert kept_log.safe_value({"kept": 3, "Maria Lopez": 1, "why": "she said no"}) == {
        "kept": 3, kept_log.LEFT_OUT: 1, "why": kept_log.LEFT_OUT,
    }
    assert kept_log.safe_value(["maria", "lopez"]) == "[2 items]"


def test_error_text_never_reaches_the_file(log: logging.Logger, tmp_path: Path) -> None:
    response = httpx.Response(429, request=httpx.Request("POST", "https://example.com"))
    refused = httpx.HTTPStatusError("secret words", request=response.request, response=response)
    log.warning("relations call failed (%s); retrying chunk %s", refused, UUID)
    try:
        raise ValueError("secret words")
    except ValueError:
        log.exception("answer failed")
    text = _text(tmp_path)
    assert "secret" not in text
    assert f"relations call failed (HTTPStatusError(429)); retrying chunk {UUID}" in text
    assert "answer failed | ValueError at test_kept_log.py:" in text
    assert len(text.splitlines()) == 2


def test_wording_survives_a_number_that_was_left_out() -> None:
    record = logging.LogRecord("brain", logging.INFO, "", 1, "took %d", ("secret words",), None)
    assert kept_log._SafeFormatter().format(record).endswith("INFO brain took %d")


def test_a_model_call_line_keeps_its_stage(log: logging.Logger, tmp_path: Path) -> None:
    record = {"model": "openai/gpt-5.6-luna", "stage": "recommend", "http_status": 200,
              "error_code": "The prompt was: secret words"}
    log.info("openrouter-call %s", json.dumps(record, sort_keys=True))
    line = _text(tmp_path)
    kept = json.loads(line.split("openrouter-call ", 1)[1])
    assert kept == {**record, "error_code": kept_log.LEFT_OUT}


@pytest.mark.parametrize(
    ("name", "level", "args", "wanted"),
    [
        ("brain.worker", logging.INFO, (), True),
        ("httpx", logging.INFO, ("x",), False),
        ("psycopg.pool", logging.WARNING, ("x",), True),
        ("somelib", logging.WARNING, (), True),
        ("__main__", logging.INFO, (), True),
        ("uvicorn.error", logging.ERROR, (), True),
        ("uvicorn.access", logging.INFO, ("x",), False),
    ],
)
def test_which_lines_are_kept(name: str, level: int, args: tuple, wanted: bool) -> None:
    record = logging.LogRecord(name, level, __file__, 1, "text", args, None)
    assert kept_log._wanted(record) is wanted


def test_a_library_keeps_its_place_but_never_its_wording() -> None:
    record = logging.LogRecord(
        "psycopg.pool", logging.WARNING, "/lib/pool.py", 712,
        "secret words", ("secret words", TimeoutError("secret words")), None,
    )
    line = kept_log._SafeFormatter().format(record)
    assert "secret" not in line
    assert "WARNING psycopg.pool library message at pool.py:712" in line
    assert "TimeoutError" in line


def test_our_own_wording_is_always_fixed_text() -> None:
    """The wording is kept as it is, so data belongs in the arguments."""
    levels = {"debug", "info", "warning", "error", "exception", "critical", "log"}
    built = []
    for path in sorted(Path(kept_log.__file__).parent.rglob("*.py")):
        for call in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(call, ast.Call):
                continue
            name = ast.unparse(call.func)
            owner, _, method = name.rpartition(".")
            if method in levels and "log" in owner.lower():
                words = call.args[1 if method == "log" else 0]
                if ast.unparse(words) == "'evidence withheld on %s: ' + why":
                    continue  # mail_privacy.unavailable: ``why`` is checked below.
            elif path.name == "mail_privacy.py" and name == "unavailable":
                words = call.args[0]
            else:
                continue
            if not (isinstance(words, ast.Constant) and isinstance(words.value, str)):
                built.append(f"{path.name}:{call.lineno}")
    assert built == []


def test_a_full_disk_never_reaches_the_caller(
    log: logging.Logger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FullDisk:
        def tell(self) -> int:
            raise OSError(28, "No space left on device")

        write = flush = lambda self, *_: self.tell()

        def close(self) -> None:
            pass

    handler = next(h for h in log.handlers if isinstance(h, kept_log.KeptLog))
    good = handler.stream
    monkeypatch.setattr(handler, "stream", FullDisk())
    log.warning("work goes on")
    monkeypatch.setattr(handler, "stream", good)
    log.warning("space again")
    assert "space again" in _text(tmp_path)


def test_a_full_day_says_so_once_and_stops(
    log: logging.Logger, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log.info("first")
    monkeypatch.setattr(kept_log, "MAX_DAY_BYTES", 10)
    for _ in range(3):
        log.info("later")
    text = _text(tmp_path)
    assert text.count("kept log is full") == 1
    assert "later" not in text


def test_a_new_day_starts_a_file_and_the_oldest_goes(tmp_path: Path) -> None:
    for day in range(1, 9):
        (tmp_path / f"{kept_log.FILE_NAME}.2026-12-{day:02d}").write_text("x\n")
    handler = kept_log.KeptLog(str(tmp_path))
    try:
        handler.rolloverAt = int(time.time()) - 1
        handler.emit(logging.LogRecord("brain", logging.INFO, "", 1, "new day", None, None))
    finally:
        handler.close()
    assert "new day" in _text(tmp_path)
    assert len(list(tmp_path.glob(f"{kept_log.FILE_NAME}.*"))) == kept_log.OLD_FILES == 6


def test_a_storage_fault_does_not_stop_the_service(tmp_path: Path) -> None:
    blocked = tmp_path / "file"
    blocked.write_text("")
    before = list(logging.getLogger().handlers)
    kept_log.start(str(blocked / "logs"))
    kept_log.start(None)
    assert logging.getLogger().handlers == before


def test_lines_from_before_a_restart_are_read_with_the_log_reader_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain.main import app

    now = datetime.now(UTC)
    yesterday = now - timedelta(days=1)

    def line(at: datetime, text: str) -> str:
        return f"{at.strftime(kept_log.TIME_FORMAT)} WARNING brain.worker {text}\n"

    (tmp_path / f"{kept_log.FILE_NAME}.{yesterday:%Y-%m-%d}").write_text(
        line(yesterday, "job claim failed") + line(yesterday, "other")
    )
    (tmp_path / kept_log.FILE_NAME).write_text(line(now, "job claim failed"))

    token = "R" * 48
    settings = SimpleNamespace(
        brain_intake_log_reader_sha256=hashlib.sha256(token.encode()).hexdigest(),
        brain_shared_token="a different test token",
        brain_log_dir=str(tmp_path),
    )
    monkeypatch.setattr("brain.api.deps.get_settings", lambda: settings)
    monkeypatch.setattr("brain.api.logs.get_settings", lambda: settings)
    client = TestClient(app)  # Not entered: start-up needs a database.
    reader = {"Authorization": f"Bearer {token}"}

    assert client.get("/logs").status_code == 401
    assert client.get("/logs", headers={"x-brain-token": "a different test token"}).status_code == 401

    recent = client.get("/logs", headers=reader)
    assert recent.headers["cache-control"] == "no-store"
    assert recent.json()["matched"] == 1

    both = client.get(
        "/logs",
        headers=reader,
        params={"since": (now - timedelta(days=2)).isoformat(),
                "contains": "job claim failed", "limit": 1},
    ).json()
    assert both["matched"] == 2
    assert both["lines"] == [line(now, "job claim failed").rstrip()]

    settings.brain_log_dir = None
    assert client.get("/logs", headers=reader).status_code == 503
