"""The shared AI-call helper always sends the job name with the request (#2101)."""

from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from brain import glossary, llm, provider_registry, route_guard, seats, stage_chat
from brain.answer import answer as answer_mod
from brain.config import Settings
from brain.eval import draft
from brain.eval import run as eval_run

MESSAGES = [{"role": "user", "content": "synthetic question"}]
PRIMARY = "gpt-6-luna"
# Not the built-in runner-up of PRIMARY, so only the configured backup can reach it.
STAGE_BACKUP = "z-ai/glm-5.3"


class CallerError(RuntimeError):
    pass


def _settings() -> Settings:
    return Settings(
        openrouter_api_key="router-key",
        straitly_api_key="straitly-key",
        brain_meta_api_key="meta-key",
    )


def _send(stage: str = "process", **kwargs: Any) -> dict[str, Any]:
    options: dict[str, Any] = {"error_cls": CallerError, "label": "test call", "timeout": 5.0}
    return stage_chat.stage_chat(stage, MESSAGES, _settings(), **{**options, **kwargs})


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    """Record what reaches the shared senders instead of calling a provider."""
    calls: list[tuple[str, dict[str, Any], dict[str, Any]]] = []

    def recorder(name: str) -> Any:
        def record(payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            calls.append((name, payload, kwargs))
            return {"choices": [{"message": {"content": "{}"}}]}

        return record

    monkeypatch.setattr(seats, "stage_model", lambda _s, _stage: PRIMARY)
    monkeypatch.setattr(llm, "post_chat_with_rescue", recorder("plain"))
    monkeypatch.setattr(llm, "post_chat_json_body", recorder("json"))
    return calls


@pytest.fixture
def refused_primary(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The main model refuses; ``process`` and ``grade`` have a configured backup."""
    models: list[str] = []

    def post(_url: str, **kwargs: Any) -> httpx.Response:
        model = kwargs["json"]["model"]
        models.append(model)
        if model.endswith(PRIMARY):
            return httpx.Response(400, json={"error": {"code": "content_refused"}})
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: [])
    monkeypatch.setattr(llm, "report_observation", lambda **_kw: None)
    monkeypatch.setattr(route_guard, "notify_owner_of_guard", lambda *_a, **_kw: False)
    monkeypatch.setattr(seats, "_shared_ai_seats", lambda _s: {})
    monkeypatch.setattr(
        seats, "_shared_stage_fallbacks", {"process": STAGE_BACKUP, "grade": STAGE_BACKUP}
    )
    monkeypatch.setattr(llm.httpx, "post", post)
    route_guard.clear_cache()
    llm._route_disabled_until.clear()
    return models


def test_missing_model_raises_callers_error(
    monkeypatch: pytest.MonkeyPatch, sent: list[Any]
) -> None:
    monkeypatch.setattr(seats, "stage_model", lambda _s, _stage: None)
    with pytest.raises(CallerError, match="stage process"):
        _send()
    with pytest.raises(CallerError, match="caller's own words"):
        _send(missing_model="caller's own words")
    assert sent == []


def test_unknown_stage_is_refused(sent: list[Any]) -> None:
    with pytest.raises(ValueError, match="unknown model stage 'proces'"):
        _send("proces", model=PRIMARY)
    assert sent == []


@pytest.mark.parametrize("stage", ["ops_extract", "ops_blind_verify"])
def test_operational_chat_keeps_its_seat_and_send_guard(stage: str, sent: list[Any]) -> None:
    def before_send(_payload: dict[str, Any]) -> None:
        pass

    _send(stage, model=PRIMARY, fallback_model=STAGE_BACKUP, parse=json.loads, before_send=before_send)
    (sender, payload, options), = sent
    assert sender == "json"
    assert payload["model"] == PRIMARY
    assert options["stage"] == stage
    assert options["fallback_model"] == STAGE_BACKUP
    assert options["before_send"] is before_send


def test_request_matches_previous_shape(
    sent: list[tuple[str, dict[str, Any], dict[str, Any]]],
) -> None:
    def check(_payload: dict[str, Any]) -> None:
        return None

    _send(max_tokens=900, response_format={"type": "json_object"})
    _send(
        "vision",
        model="other-model",
        temperature=None,
        reasoning={"effort": "low"},
        extra={"provider": {"data_collection": "deny"}},
        task_scopes=("vision_tagging",),
        before_send=check,
        _allow_model_fallback=False,
    )
    _send(parse=_strict_parse)

    sender, payload, options = sent[0]
    assert sender == "plain"
    assert payload == {
        "model": PRIMARY,
        "messages": MESSAGES,
        "temperature": 0,
        "max_tokens": 900,
        "response_format": {"type": "json_object"},
    }
    assert (options["stage"], options["label"], options["timeout"]) == ("process", "test call", 5.0)
    assert options["error_cls"] is CallerError
    assert options["_allow_model_fallback"] is True

    # Options that are not given must not appear in the request.
    sender, payload, options = sent[1]
    assert sender == "plain"
    assert payload == {
        "model": "other-model",
        "messages": MESSAGES,
        "reasoning": {"effort": "low"},
        "provider": {"data_collection": "deny"},
    }
    assert options["stage"] == "vision"
    assert options["task_scopes"] == ("vision_tagging",)
    assert options["before_send"] is check
    assert options["_allow_model_fallback"] is False

    sender, _payload, options = sent[2]
    assert sender == "json"
    assert options["parse"] is _strict_parse
    assert options["stage"] == "process"


def test_refused_primary_uses_the_stage_backup(
    refused_primary: list[str], caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level("INFO", logger=llm.logger.name):
        body = _send(model=PRIMARY)
    # Both attempts are logged under the job they were for.
    logged = [r.getMessage() for r in caplog.records if "openrouter-call {" in r.getMessage()]
    assert len(logged) == 2 and all('"stage": "process"' in line for line in logged)
    assert body["model"] == STAGE_BACKUP
    assert len(refused_primary) == 2
    assert refused_primary[0].endswith(PRIMARY)
    assert refused_primary[1].endswith("glm-5.3")


def _check_one_sentence(
    monkeypatch: pytest.MonkeyPatch, surface: str
) -> str | None:
    """One support check inside an answer; the backup finds the sentence supported."""

    verdicts: dict[int, str | None] = {}

    def answer(*_a: Any, **_kw: Any) -> dict[str, Any]:
        verdicts.update(
            answer_mod._check_wave([(0, "A claim.", ["A quote."])], _settings())[0]
        )
        return {}

    def post(url: str, **kwargs: Any) -> httpx.Response:
        response = refuse(url, **kwargs)
        if response.status_code != 200:
            return response
        content = json.dumps({"support": "supported"})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    refuse = llm.httpx.post
    monkeypatch.setattr(llm.httpx, "post", post)
    monkeypatch.setitem(seats._shared_stage_fallbacks, "flat", STAGE_BACKUP)
    monkeypatch.setattr(answer_mod, "stage_model", lambda _s, _stage: PRIMARY)
    monkeypatch.setattr(answer_mod, "_record_trace", lambda *_a: None)
    monkeypatch.setattr(answer_mod, "_answer_question_inner", answer)
    answer_mod.answer_question("q", surface=surface)
    return verdicts[0]


def test_scoring_support_check_never_switches_model(
    monkeypatch: pytest.MonkeyPatch, refused_primary: list[str]
) -> None:
    """A different checking model would change scores without the answers changing (#2209)."""
    assert _check_one_sentence(monkeypatch, "eval") is None
    assert refused_primary and all(model.endswith(PRIMARY) for model in refused_primary)


def test_employee_support_check_still_uses_the_backup(
    monkeypatch: pytest.MonkeyPatch, refused_primary: list[str]
) -> None:
    assert _check_one_sentence(monkeypatch, "web") == "supported"
    assert refused_primary[-1].endswith("glm-5.3")


def test_a_banned_model_is_not_used_as_the_backup(
    monkeypatch: pytest.MonkeyPatch, refused_primary: list[str]
) -> None:
    """The glossary and question drafts never use the frontier model (#2101)."""
    with pytest.raises(CallerError):
        _send(model=PRIMARY, never_model="z-ai/glm-5.3")
    assert refused_primary and all(model.endswith(PRIMARY) for model in refused_primary)

    monkeypatch.setattr(
        seats, "_shared_stage_fallbacks", {"intake_gate": STAGE_BACKUP, "process": STAGE_BACKUP}
    )
    for ask, error in (
        (lambda s: glossary._ask("q", PRIMARY, s, stage="intake_gate"), glossary.GlossaryError),
        (lambda s: draft._ask("q", PRIMARY, s), draft.DraftError),
    ):
        route_guard.clear_cache()
        with pytest.raises(error):
            ask(_settings().model_copy(update={"brain_frontier_model": STAGE_BACKUP}))
    assert all(model.endswith(PRIMARY) for model in refused_primary)

    # Any other backup still works.
    route_guard.clear_cache()
    assert _send(model=PRIMARY, never_model="some/other")["model"] == STAGE_BACKUP


def test_grading_has_no_stage_backup(
    monkeypatch: pytest.MonkeyPatch, refused_primary: list[str]
) -> None:
    monkeypatch.setattr(eval_run, "stage_model", lambda _s, _stage: PRIMARY)
    with pytest.raises(eval_run.EvalError):
        eval_run._post_chat(MESSAGES, _settings())
    # No other model at all, neither the configured nor the built-in runner-up.
    assert refused_primary
    assert all(model.endswith(PRIMARY) for model in refused_primary)


def test_extra_cannot_replace_the_model_or_messages(sent: list[Any]) -> None:
    for field in ("model", "messages"):
        with pytest.raises(ValueError, match="extra must not"):
            _send(extra={field: "other"})
    assert sent == []


def _strict_parse(content: str) -> Any:
    try:
        return json.loads(content)
    except ValueError as exc:
        raise CallerError("reply is not JSON") from exc


def test_malformed_reply_gets_one_repair_re_ask(monkeypatch: pytest.MonkeyPatch) -> None:
    """Goes through the real JSON sender: only the provider is faked."""
    replies = ["not json", '{"ok": true}']
    requests: list[dict[str, Any]] = []

    def post(_url: str, **kwargs: Any) -> httpx.Response:
        requests.append(kwargs["json"])
        content = replies[len(requests) - 1]
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: [])
    monkeypatch.setattr(llm, "report_observation", lambda **_kw: None)
    monkeypatch.setattr(llm.httpx, "post", post)
    route_guard.clear_cache()
    body = _send(model=PRIMARY, max_tokens=100, parse=_strict_parse)
    assert llm.message_content(body) == '{"ok": true}'
    assert len(requests) == 2
    assert requests[1]["messages"][:1] == MESSAGES
    assert requests[1]["messages"][1]["content"] == "not json"


def _calls_without_a_stage(source: str) -> list[int]:
    """Lines that call a shared sender without saying which job it is for."""
    senders = {"post_chat_with_rescue", "post_chat_json_body"}
    return [
        node.lineno
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and getattr(node.func, "attr", getattr(node.func, "id", None)) in senders
        and "stage" not in {keyword.arg for keyword in node.keywords}
    ]


def test_every_ai_call_names_its_stage() -> None:
    assert _calls_without_a_stage("llm.post_chat_with_rescue({}, label='x')") == [1]
    assert _calls_without_a_stage("post_chat_json_body({}, stage=None)") == []

    package = Path(stage_chat.__file__).parent
    missing: list[str] = []
    direct: set[str] = set()
    for path in sorted(package.rglob("*.py")):
        name = path.relative_to(package).as_posix()
        source = path.read_text(encoding="utf-8")
        missing += [f"{name}:{line}" for line in _calls_without_a_stage(source)]
        if "post_chat_with_rescue(" in source or "post_chat_json_body(" in source:
            direct.add(name)
    assert missing == []
    # Everything else goes through stage_chat; grading has no backup, on purpose.
    assert direct == {"llm.py", "stage_chat.py", "eval/run.py"}
