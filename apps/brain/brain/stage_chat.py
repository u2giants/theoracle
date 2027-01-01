"""One way to send a chat request for a named job (#2101).

Every feature used to build its own request, and many forgot to say which job
it was for, so the backup model chosen for that job in POP Admin was not used.
Here the stage picks the model and always travels with the request.

Quality grading (``eval/run.py``) does not use this module: a different grader
would change scores without the answers changing.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from brain import llm, route_guard, seats
from brain.config import Settings

_OPERATIONAL_CHAT_STAGES = frozenset({"ops_extract", "ops_blind_verify", "ops_triage"})


def stage_chat(
    stage: str,
    messages: list[dict[str, Any]],
    settings: Settings,
    *,
    error_cls: type[Exception],
    label: str,
    timeout: float,
    temperature: float | None = 0,
    max_tokens: int | None = None,
    response_format: dict[str, Any] | None = None,
    reasoning: dict[str, Any] | None = None,
    extra: dict[str, Any] | None = None,
    model: str | None = None,
    fallback_model: str | None = None,
    missing_model: str | None = None,
    parse: Callable[[str], Any] | None = None,
    task_scopes: tuple[str, ...] = ("text",),
    before_send: Callable[[dict[str, Any]], None] | None = None,
    never_model: str | None = None,
    tested_models: frozenset[str] | None = None,
    _allow_model_fallback: bool = True,
) -> dict[str, Any]:
    """Send ``messages`` for ``stage`` and return the response body.

    ``model`` and ``fallback_model`` can pass the choices from a seat already
    read by the caller. Operational stages require the caller to pass the
    primary model from their operational seat.
    ``missing_model`` is the caller's text for "no model is set".
    Options left as ``None`` are not sent. ``extra`` holds any other request
    field, such as ``provider``; it cannot replace the model or messages.

    ``never_model`` is a model this job must not use even as a backup; when the
    backup is that model, a refused call fails instead.

    ``tested_models`` are the only models this job accepts, by bare name. Any
    other choice on POP Admin is refused before a call is sent, and an untested
    backup is never used: the call fails and the work waits.

    With ``parse``, a reply that is not the wanted JSON gets one repair re-ask
    (``llm.post_chat_json_body``). ``parse`` must raise ``error_cls`` for a bad
    reply: any other error is treated as a fault and is not re-asked.
    """
    if stage not in seats.STAGES and stage not in _OPERATIONAL_CHAT_STAGES:
        raise ValueError(f"unknown model stage {stage!r}")
    if extra and extra.keys() & {"model", "messages"}:
        raise ValueError("extra must not set the model or messages")
    if not model and stage in seats.STAGES:
        model = seats.stage_model(settings, stage)
    if not model:
        raise error_cls(
            missing_model or f"no model is set for stage {stage} on POP Admin AI Settings"
        )
    if never_model or tested_models is not None:
        backup = fallback_model or seats.stage_fallback_model(
            settings, stage, primary_model=model, task_scopes=task_scopes
        )
        if never_model and backup and route_guard._norm_model(backup) == route_guard._norm_model(never_model):
            _allow_model_fallback = False
        if tested_models is not None:
            tested = {route_guard._norm_model(name) for name in tested_models}
            if route_guard._norm_model(model) not in tested:
                raise error_cls(f"{model} was not tested for {label}; choose a tested model for stage {stage}")
            if not backup or route_guard._norm_model(backup) not in tested:
                _allow_model_fallback = False
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
    }
    optional = {
        "temperature": temperature,
        "max_tokens": max_tokens,
        "response_format": response_format,
        "reasoning": reasoning,
    }
    payload.update({key: value for key, value in optional.items() if value is not None})
    payload.update(extra or {})
    options: dict[str, Any] = {
        "settings": settings,
        "timeout": timeout,
        "error_cls": error_cls,
        "label": label,
        "task_scopes": task_scopes,
        "before_send": before_send,
        "fallback_model": fallback_model,
        "_allow_model_fallback": _allow_model_fallback,
    }
    if parse is not None:
        return llm.post_chat_json_body(payload, stage=stage, parse=parse, **options)
    return llm.post_chat_with_rescue(payload, stage=stage, **options)


def ops_chat(
    stage: str,
    messages: list[dict[str, Any]],
    settings: Settings,
    *,
    model: str,
    backup: str | None,
    error_cls: type[Exception],
    timeout: float,
    max_tokens: int = 192,
) -> dict[str, Any]:
    """Send a chat request for an Oracle v4 ``ops_*`` seat with its configured backup."""
    return llm.post_chat_with_rescue(
        {"model": model, "max_tokens": max_tokens, "messages": messages},
        settings=settings,
        timeout=timeout,
        error_cls=error_cls,
        label=stage,
        stage=stage,
        fallback_model=backup,
        _allow_model_fallback=bool(backup),
    )
