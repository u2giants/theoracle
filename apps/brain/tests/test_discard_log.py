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


def _ask_twice(
    monkeypatch: pytest.MonkeyPatch, versions: list[int]
) -> tuple[Any, list[int]]:
    """A question whose answer is produced through ``again_if_rights_moved``."""
    made: list[int] = []

    def produce() -> str:
        made.append(1)
        return f"answer {len(made)}"

    monkeypatch.setattr(brain_db, "get_pool", _Pool)
    monkeypatch.setattr(
        mail_copies, "current_rights_version", lambda c: versions.pop(0)
    )
    monkeypatch.setattr(mail_privacy, "redact_mail", _same)

    def answer(request: Any) -> JSONResponse:
        return JSONResponse({"answer": mail_privacy.again_if_rights_moved(produce)})

    app = Starlette(routes=[Route("/ask", answer)])
    app.add_middleware(mail_privacy.MailPrivacyMiddleware)
    return TestClient(app).get("/ask"), made


def test_rights_that_stay_put_ask_once(monkeypatch: pytest.MonkeyPatch) -> None:
    got, made = _ask_twice(monkeypatch, [7, 7, 7])
    assert got.json() == {"answer": "answer 1"} and len(made) == 1


def test_rights_that_move_once_ask_again_and_publish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    got, _ = _ask_twice(monkeypatch, [7, 8, 8])
    assert got.status_code == 200 and got.json() == {"answer": "answer 2"}


def test_rights_that_move_again_withhold_with_a_clear_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    got, made = _ask_twice(monkeypatch, [7, 8, 9, 9])
    assert got.status_code == 503 and len(made) == 2
    assert got.json() == {"detail": mail_privacy.NOT_SHOWN}


def test_no_second_try_when_the_first_took_too_long(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mail_privacy, "ASK_AGAIN_WITHIN_S", -1.0)
    got, made = _ask_twice(monkeypatch, [7, 8, 8])
    assert got.status_code == 503 and len(made) == 1


@pytest.mark.parametrize("move_rights", [False, True])
def test_mcp_batch_checks_both_answers_against_original_rights(
    monkeypatch: pytest.MonkeyPatch, move_rights: bool,
) -> None:
    from types import SimpleNamespace

    from fastapi import FastAPI

    from brain.api import mcp

    version = 7

    def dispatch(question: str) -> dict[str, str]:
        def produce() -> str:
            nonlocal version
            if move_rights and question == "second":
                version = 8
            return SECRET

        return {"answer": mail_privacy.again_if_rights_moved(produce)}

    monkeypatch.setattr(brain_db, "get_pool", _Pool)
    monkeypatch.setattr(mail_copies, "current_rights_version", lambda c: version)
    monkeypatch.setattr(mail_privacy, "redact_mail", _same)
    monkeypatch.setattr(mcp, "_dispatch", dispatch)
    monkeypatch.setattr(mcp, "get_settings", lambda: SimpleNamespace(
        oracle_mcp_token="discard-test-mcp", brain_shared_token="discard-test-brain",
    ))

    app = FastAPI()
    app.include_router(mcp.router)
    app.add_middleware(mail_privacy.MailPrivacyMiddleware)
    got = TestClient(app).post(
        "/mcp", json=["first", "second"], headers={"Authorization": "Bearer discard-test-mcp"},
    )
    if not move_rights:
        assert got.json() == [{"answer": SECRET}, {"answer": SECRET}]
        return
    assert got.status_code == 503 and SECRET not in got.text
    assert got.json() == {"detail": mail_privacy.NOT_SHOWN}
