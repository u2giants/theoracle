"""A withheld answer says why in the log, and never what was in it."""

from __future__ import annotations

import contextlib
import logging
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from brain import db as brain_db
from brain import mail_privacy
from brain.intake import mail_copies

SECRET = "words from the evidence"


class _Pool:
    def connection(self) -> Any:
        return contextlib.nullcontext(object())


def _ask(monkeypatch: pytest.MonkeyPatch, versions: list[int], redact: Any) -> Any:
    def version(conn: Any) -> int:
        if not versions:
            raise OSError(SECRET)
        return versions.pop(0)

    monkeypatch.setattr(brain_db, "get_pool", _Pool)
    monkeypatch.setattr(mail_copies, "current_rights_version", version)
    monkeypatch.setattr(mail_privacy, "redact_mail", redact)

    def answer(request: Any) -> JSONResponse:
        return JSONResponse({"answer": SECRET})

    app = Starlette(routes=[Route("/ask", answer)])
    app.add_middleware(mail_privacy.MailPrivacyMiddleware)
    return TestClient(app).get("/ask")


def _same(conn: Any, payload: Any) -> Any:
    return payload


def _broken(error: type[Exception]) -> Any:
    def redact(conn: Any, payload: Any) -> Any:
        raise error(SECRET)

    return redact


def test_unchanged_rights_answer_and_log_nothing(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="brain.mail_privacy"):
        got = _ask(monkeypatch, [7, 7], _same)
    assert got.status_code == 200 and got.json() == {"answer": SECRET}
    assert not caplog.records


@pytest.mark.parametrize(
    "versions, redact, logged",
    [
        ([7, 9, 9], _same, "rights moved from version 7 to 9"),
        ([7, 7], _broken(RuntimeError), "privacy check failed (RuntimeError)"),
        # A ValueError from the check must not pass for "not JSON": fail closed.
        ([7, 7], _broken(ValueError), "privacy check failed (ValueError)"),
        ([], _same, "rights version unreadable (OSError)"),
    ],
)
def test_withheld_answer_names_its_reason_and_no_content(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    versions: list[int],
    redact: Any,
    logged: str,
) -> None:
    with caplog.at_level(logging.WARNING, logger="brain.mail_privacy"):
        got = _ask(monkeypatch, versions, redact)
    assert got.status_code == 503 and SECRET not in got.text
    assert logged in caplog.text and "/ask" in caplog.text
    assert SECRET not in caplog.text
