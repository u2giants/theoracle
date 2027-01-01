"""Permanent provider failures stop retries and try one qualified runner-up."""

from __future__ import annotations

import json
import logging
import time
from typing import Any
from unittest.mock import Mock

import httpx
import pytest

from brain import embed as embed_mod
from brain import llm, provider_registry, route_guard, worker
from brain.config import Settings
from brain.extract import decisions, relations
from brain.resolve import resolve


@pytest.fixture(autouse=True)
def _quiet_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: [])
    monkeypatch.setattr(llm, "report_observation", lambda **_kw: None)
    monkeypatch.setattr(route_guard, "notify_owner_of_guard", lambda *_a, **_kw: False)
    route_guard.clear_cache()
    llm._route_disabled_until.clear()


def _settings() -> Settings:
    return Settings(openrouter_api_key="router-key", straitly_api_key="straitly-key", brain_meta_api_key="meta-key")


@pytest.mark.parametrize(
    ("status", "error", "primary_response"),
    [
        (400, {"code": "content_refused", "retryable": False}, None),
        (403, {"code": "model_not_allowed_for_key"}, None),
        (200, None, {"choices": [{"finish_reason": "content_filter", "message": {"content": None}}]}),
        (200, None, {"choices": [{"finish_reason": "stop", "message": {"content": None, "refusal": "no"}}]}),
    ],
)
def test_one_shot_runner_up_after_permanent_provider_failure(
    monkeypatch: pytest.MonkeyPatch, status: int, error: dict[str, Any] | None,
    primary_response: dict[str, Any] | None,
) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    def post(url: str, **kwargs: Any) -> httpx.Response:
        calls.append((url, kwargs["json"]))
        if "meta.ai" in url:
            return httpx.Response(200, json={"id": "fb-id", "choices": [{"message": {"content": "ok"}}]})
        if status != 200:
            return httpx.Response(status, json={"error": error})
        return httpx.Response(200, json=primary_response)

    monkeypatch.setattr(llm.httpx, "post", post)
    body = llm.post_chat_with_rescue(
        {"model": "gpt-6-luna", "messages": []}, settings=_settings(), timeout=1,
        error_cls=RuntimeError, label="test", stage="resolve",
    )
    assert body["choices"][0]["message"]["content"] == "ok"
    assert [c[1]["model"] for c in calls] == ["gpt-6-luna", "muse-ember-1.1"]


def test_both_models_non_retryable_stops_and_marks_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        llm.httpx, "post",
        lambda *_a, **_k: httpx.Response(400, json={"error": {"code": "content_refused"}}),
    )
    with pytest.raises(RuntimeError) as caught:
        llm.post_chat_with_rescue(
            {"model": "gpt-6-luna"}, settings=_settings(), timeout=1,
            error_cls=RuntimeError, label="test", stage="resolve",
        )
    assert getattr(caught.value, "non_retryable", False)


def test_refusal_does_not_run_empty_rescue(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []

    def post(url: str, **kwargs: Any) -> httpx.Response:
        sent.append(kwargs["json"]["model"])
        if "meta.ai" in url:
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
        return httpx.Response(200, json={"choices": [{"finish_reason": "content_filter", "message": {"content": None}}]})

    monkeypatch.setattr(llm.httpx, "post", post)
    llm.post_chat_with_rescue(
        {"model": "gpt-6-luna"}, settings=_settings(), timeout=1,
        error_cls=RuntimeError, label="test", stage="resolve",
    )
    assert sent == ["gpt-6-luna", "muse-ember-1.1"]


def test_http_error_log_includes_request_id_and_error_code(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="brain.llm")
    response = httpx.Response(400, headers={"X-Request-Id": " req-1 "}, json={"error": {"code": "content_refused"}})
    llm.log_openrouter_call(
        model="m", caller="test", started=time.monotonic(), response=response,
        data=response.json(), error_class="other", error_code="content_refused",
    )
    record = next(r for r in caplog.records if r.getMessage().startswith("openrouter-call "))
    line = json.loads(record.getMessage().split(" ", 1)[1])
    assert line["request_id"] == "req-1" and line["error_code"] == "content_refused"


def test_non_retryable_relations_and_resolve_do_not_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def fail(*_args: Any, **_kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        raise llm.mark_non_retryable(RuntimeError("HTTP 400: refused"))

    monkeypatch.setattr(relations, "_call_model", fail)
    with pytest.raises(RuntimeError):
        relations._call_with_retries("p", "c", relations._Counters(_settings()))
    assert calls == 1

    frontier = resolve._Frontier(_settings())
    calls = 0
    monkeypatch.setattr(frontier, "_ask_once", fail)
    with pytest.raises(RuntimeError):
        frontier.ask("p")
    assert calls == 1


def test_pop_admin_fallback_precedes_builtin(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain import seats

    monkeypatch.setattr(seats, "_shared_ai_seats", lambda _s: {})
    monkeypatch.setattr(seats, "_shared_stage_fallbacks", {"resolve": "z-ai/glm-5.3"})
    monkeypatch.setattr(llm, "has_provider_key", lambda model, _s: True)
    assert seats.stage_fallback_model(_settings(), "resolve", primary_model="gpt-6-luna") == "z-ai/glm-5.3"
    assert (
        seats.stage_fallback_model(_settings(), "answer", primary_model="anthropic/claude-haiku-5.5")
        == "meta-direct/muse-ember-1.1"
    )


def test_no_builtin_backup_is_a_retired_model() -> None:
    from brain import seats

    tables = [*seats._STAGE_RUNNER_UPS.values(), seats._GENERIC_RUNNER_UPS]
    named = {name for table in tables for pair in table.items() for name in pair}
    assert not [name for name in named if name.endswith("muse-spark-1.3-contributor")]


@pytest.mark.parametrize("status", [400, 401, 403, 404])
def test_embeddings_do_not_retry_non_retryable_http(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    calls = 0

    def post(*_args: Any, **_kwargs: Any) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, json={"error": {"code": f"http_{status}"}})

    monkeypatch.setattr(embed_mod, "stage_model", lambda _s, _stage: "m/embed")
    monkeypatch.setattr(embed_mod.httpx, "post", post)
    with pytest.raises(embed_mod.EmbedError):
        embed_mod._post_embeddings(["x"], _settings())
    assert calls == 1


def test_decisions_non_retryable_error_is_persisted_and_skipped(
    db: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, read_state, map_eligible) "
        "VALUES ('transcript', 'retry-stop', 'cmap/test/retry-stop', 'retry-stop-sha', 10, 'read', true) "
        "RETURNING id::text"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count, passage_kind) "
        "VALUES (%s, 0, '{}'::jsonb, 'This is a rule passage with enough content.', 20, 'rule')",
        (source_id,),
    )
    db.commit()

    monkeypatch.setattr(
        decisions, "call_model",
        lambda *_a, **_k: (_ for _ in ()).throw(llm.mark_non_retryable(decisions.DecisionsError("HTTP 400: content_refused"))),
    )
    with pytest.raises(decisions.DecisionsError) as caught:
        decisions.extract_source(source_id, _settings())
    assert getattr(caught.value, "non_retryable", False)
    with db.cursor() as cur:
        assert cur.execute(
            "SELECT model, payload, error FROM cmap.extraction WHERE stage = 'decision' AND chunk_id IN "
            "(SELECT id FROM cmap.chunk WHERE source_id = %s)", (source_id,),
        ).fetchone() == ("-", {}, "HTTP 400: content_refused")
        assert decisions.eligible_chunks(cur, source_id, decisions.prompt_hash()) == []
    db.commit()


def test_non_retryable_job_fails_on_first_attempt(db: Any) -> None:
    job_id = db.execute(
        "INSERT INTO cmap.job (kind, payload, state, attempts, started_at) "
        "VALUES ('evaluate', '{}'::jsonb, 'running', 1, now()) RETURNING id"
    ).fetchone()[0]
    db.commit()
    assert worker.finish_job(job_id, "permanent", non_retryable=True) == "failed"
    assert db.execute("SELECT state FROM cmap.job WHERE id = %s", (job_id,)).fetchone()[0] == "failed"


def test_403_model_disabled_suspends_route_for_subsequent_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    urls: list[str] = []

    def post(url: str, **kwargs: Any) -> httpx.Response:
        urls.append(url)
        if "meta.ai" in url:
            return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})
        return httpx.Response(403, json={"error": {"code": "model_not_allowed_for_key", "message": "This model is turned off for this API key."}})

    monkeypatch.setattr(llm.httpx, "post", post)
    llm.post_chat_with_rescue({"model": "gpt-6-luna"}, settings=_settings(), timeout=1, error_cls=RuntimeError, label="test", stage="resolve")
    llm.post_chat_with_rescue({"model": "gpt-6-luna"}, settings=_settings(), timeout=1, error_cls=RuntimeError, label="test", stage="resolve")
    assert sum("straitly" in u for u in urls) == 1
    assert sum("meta.ai" in u for u in urls) == 2


def test_oversized_attachment_does_not_fallback_to_second_model(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = 0

    def post(url: str, **kwargs: Any) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, json={"error": {"code": "invalid_attachment", "message": "Inline attachment is larger than the 10 MB limit."}})

    monkeypatch.setattr(llm.httpx, "post", post)
    with pytest.raises(RuntimeError) as caught:
        llm.post_chat_with_rescue({"model": "gpt-6-luna"}, settings=_settings(), timeout=1, error_cls=RuntimeError, label="vision", stage="vision")
    assert getattr(caught.value, "non_retryable", False)
    assert calls == 1


def test_vision_batch_error_preserves_non_retryable_flag() -> None:
    from brain.read import vision

    with pytest.raises(vision.VisionError) as caught:
        vision._decode_batch_visual({"error": 'HTTP 400: {"error":{"code":"content_refused"}}'}, None)
    assert getattr(caught.value, "non_retryable", False)


def test_explicit_retry_permission_survives_http_400(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        llm.httpx, "post",
        lambda *_a, **_k: httpx.Response(400, json={"error": {"retryable": True}}),
    )
    with pytest.raises(RuntimeError, match="HTTP 400") as caught:
        llm.post_chat_with_rescue(
            {"model": "gpt-6-luna"}, settings=_settings(), timeout=1,
            error_cls=RuntimeError, label="test", stage="resolve",
        )
    assert not llm.is_non_retryable_exception(caught.value)


def test_workflow_fallback_strips_anthropic_settings_and_keeps_timeout_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from brain import seats
    from brain.read import vision

    def fallback(_settings: Settings, stage: str, **_kwargs: Any) -> str:
        assert stage == "workflow_vision"
        return "meta-direct/muse-ember-1.1"

    def post(url: str, **kwargs: Any) -> httpx.Response:
        if "meta.ai" in url:
            assert kwargs["json"]["model"] == "muse-ember-1.1"
            assert "_anthropic_effort" not in kwargs["json"]
            assert "reasoning" not in kwargs["json"]
            assert "provider" not in kwargs["json"]
            raise httpx.ReadTimeout("runner-up timed out")
        return httpx.Response(403, json={"error": {"code": "model_not_allowed_for_key"}})

    monkeypatch.setattr(seats, "stage_fallback_model", fallback)
    monkeypatch.setattr(llm.httpx, "post", post)
    with pytest.raises(httpx.ReadTimeout) as caught:
        vision._send_vision(
            {"model": "anthropic-direct/claude-opus-5-5",
             "messages": [{"role": "user", "content": "Read the diagram"}],
             "_anthropic_effort": "medium",
             "reasoning": {"effort": "medium"},
             "provider": {"require_parameters": True}},
            Settings(anthropic_api_key="direct", brain_meta_api_key="meta-key"),
            stage="workflow_vision",
        )
    assert not llm.is_non_retryable_exception(caught.value)


def test_decisions_credit_the_runner_up(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(decisions, "stage_model", lambda *_: "gpt-6-luna")

    def post(url: str, **_kwargs: Any) -> httpx.Response:
        if "meta.ai" in url:
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"decisions":[]}'}}]})
        return httpx.Response(403, json={"error": {"code": "model_not_allowed_for_key"}})

    monkeypatch.setattr(llm.httpx, "post", post)
    assert decisions.call_model("A rule passage", _settings(), "relations") == (
        [], "meta-direct/muse-ember-1.1",
    )


@pytest.mark.parametrize(("message", "status", "code"), [
    ("HTTP 401: invalid_api_key", 401, "invalid_api_key"),
    ("decisions: route guard active for openrouter/meta-direct/muse-ember-1.1", None, "route_disabled"),
    ("decisions: route guard active for openrouter/meta-direct/muse-ember-1.1", None, "content_refusal"),
])
def test_decisions_account_error_does_not_permanently_skip_passage(
    db: Any, monkeypatch: pytest.MonkeyPatch, message: str, status: int | None, code: str,
) -> None:
    source_id = db.execute(
        "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes, read_state, map_eligible) "
        "VALUES ('transcript', 'auth-outage', 'cmap/test/auth-outage', 'auth-outage-sha', 10, 'read', true) "
        "RETURNING id::text"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count, passage_kind) "
        "VALUES (%s, 0, '{}'::jsonb, 'This is a rule passage with enough content.', 20, 'rule')",
        (source_id,),
    )
    db.commit()

    monkeypatch.setattr(
        decisions, "call_model",
        lambda *_a, **_k: (_ for _ in ()).throw(
            llm.mark_non_retryable(
                decisions.DecisionsError(message), status_code=status, error_code=code,
            )
        ),
    )
    with pytest.raises(decisions.DecisionsError) as caught:
        decisions.extract_source(source_id, _settings())
    assert not llm.is_non_retryable_exception(caught.value), "the job must retry after the outage"
    with db.cursor() as cur:
        assert len(decisions.eligible_chunks(cur, source_id, decisions.prompt_hash())) == 1
    db.commit()


def test_rate_limit_backs_off_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    """#768 C1: a 429 is retried with backoff on the same seat."""
    calls: list[str] = []
    replies = iter([429, 429, 200])

    def post(url: str, **kwargs: Any) -> httpx.Response:
        calls.append(kwargs["json"]["model"])
        if next(replies) == 429:
            return httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}})
        return httpx.Response(200, json={"id": "x", "choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(llm.httpx, "post", post)
    monkeypatch.setattr(llm.time, "sleep", lambda _s: None)
    body = llm.post_chat_with_rescue(
        {"model": "meta-direct/muse-ember-1.1", "messages": []}, settings=_settings(),
        timeout=1, error_cls=RuntimeError, label="test", stage="resolve",
    )
    assert body["choices"][0]["message"]["content"] == "ok"
    assert len(calls) == 3


def test_repeated_rate_limits_fall_back_and_suspend_route(monkeypatch: pytest.MonkeyPatch) -> None:
    """#768 C1: 429 after every backoff moves to the 2nd-best seat and trips the breaker."""
    calls: list[str] = []

    def post(url: str, **kwargs: Any) -> httpx.Response:
        model = kwargs["json"]["model"]
        calls.append(model)
        if "muse-ember" in model:
            return httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}})
        return httpx.Response(200, json={"id": "x", "choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setattr(llm.httpx, "post", post)
    monkeypatch.setattr(llm.time, "sleep", lambda _s: None)
    settings = _settings()
    body = _ask_ember(settings)
    assert body["model"] == "straitly-direct/openai/gpt-5-nano"
    assert calls[-1] == "gpt-5-nano"
    assert sum("muse-ember" in c for c in calls) == llm.RATE_LIMIT_RETRIES + 1
    account = llm._account(llm.META_BASE_URL, llm.meta_api_key(settings), settings)
    assert llm.model_route_breaker_open(account, "muse-ember-1.1")
    calls.clear()
    assert llm.message_content(_ask_ember(settings)) == "ok"
    assert calls == ["gpt-5-nano"]


def test_rate_limit_is_never_non_retryable() -> None:
    """#1745 must keep 429 retryable."""
    assert llm.is_non_retryable_http_error(
        httpx.Response(429, json={"error": {"code": "rate_limit_exceeded"}})
    ) == (False, None)


@pytest.mark.parametrize(
    ("status", "error", "account"),
    [
        (401, {"code": "invalid_api_key"}, True),
        (403, {"code": "model_not_allowed_for_key"}, True),
        (403, {"message": "Forbidden"}, True),
        (403, {"code": "content_policy_violation"}, False),
        (403, {"code": 403, "message": "Your input was flagged by moderation"}, False),
    ],
)
def test_policy_refusal_sent_as_403_is_not_an_account_error(
    status: int, error: dict[str, Any], account: bool,
) -> None:
    response = httpx.Response(status, json={"error": error})
    _permanent, reason = llm.is_non_retryable_http_error(response)
    exc = llm.mark_non_retryable(
        RuntimeError(f"HTTP {status}: {response.text[:200]}"), status_code=status, error_code=reason,
    )
    assert llm.is_account_or_route_error(exc) is account
    # #2038: a refused message only moves its own stage; a route failure moves every stage.
    assert route_guard.is_guardable_rejection(exc) == (True, "route_disabled" if account else "content_refusal")


def test_backfill_continues_past_a_failed_source_and_retries(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1758: one source's outage neither skips later sources nor ends the job."""
    from contextlib import nullcontext
    from types import SimpleNamespace

    asked: list[str] = []
    errors = {
        "refused": llm.mark_non_retryable(decisions.DecisionsError("content_refused")),
        "outage": decisions.DecisionsError("every call failed"),
    }

    def extract(sid: str) -> dict[str, int]:
        asked.append(sid)
        if sid in errors:
            raise errors[sid]
        return {"retryable_failed": 1 if sid == "partial" else 0}

    monkeypatch.setattr(decisions, "get_pool", lambda: SimpleNamespace(connection=lambda: nullcontext(Mock())))
    monkeypatch.setattr(decisions, "fill_names", lambda _conn: 0)
    monkeypatch.setattr(decisions.standing_rules, "settle", lambda _conn: 0)
    monkeypatch.setattr(decisions.standing_rules, "embed_missing", lambda *_: None)
    sources = ["refused", "outage", "fine"]
    monkeypatch.setattr(decisions, "function_sources", lambda *_: sources)
    monkeypatch.setattr(decisions, "extract_source", extract)
    with pytest.raises(decisions.DecisionsError) as caught:
        decisions.handle_decisions({"payload": {"function_id": "f"}})
    assert asked == ["refused", "outage", "fine"]
    assert caught.value is errors["outage"]

    # #2038: a source that saved some passages and missed others is asked again.
    sources[:] = ["partial", "fine"]
    with pytest.raises(decisions.DecisionsError, match="source partial") as caught:
        decisions.handle_decisions({"payload": {"function_id": "f"}})
    assert not llm.is_non_retryable_exception(caught.value)
    sources[:] = ["fine"]
    decisions.handle_decisions({"payload": {"function_id": "f"}})


def test_json_repair_doubles_the_budget_really_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1148: the gate raises a small Ember budget, so the repair must start from that."""
    budgets: list[int] = []

    def post(_url: str, **kwargs: Any) -> httpx.Response:
        budgets.append(kwargs["json"]["max_tokens"])
        content = "cut off" if len(budgets) == 1 else "{}"
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    def parse(content: str) -> Any:
        try:
            return json.loads(content)
        except ValueError as exc:
            raise RuntimeError("not JSON") from exc

    monkeypatch.setattr(llm.httpx, "post", post)
    llm.post_chat_json_body(
        {"model": "meta-direct/muse-ember-1.1", "messages": [], "max_tokens": 2000},
        stage=None,
        settings=_settings(), timeout=1, error_cls=RuntimeError, label="test", parse=parse,
    )
    assert budgets == [llm._META_EMBER_MIN_TOKENS, 2 * llm._META_EMBER_MIN_TOKENS]


def _empty_then(monkeypatch: pytest.MonkeyPatch, fallback_reply: str | None) -> list[str]:
    sent: list[str] = []

    def post(url: str, **kwargs: Any) -> httpx.Response:
        model = kwargs["json"]["model"]
        sent.append(model)
        content = None if "muse-ember" in model else fallback_reply
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "length", "message": {"content": content}}],
            "usage": {"completion_tokens": 900, "completion_tokens_details": {"reasoning_tokens": 900}},
        })

    monkeypatch.setattr(llm.httpx, "post", post)
    return sent


def _ask_ember(settings: Settings | None = None) -> dict[str, Any]:
    return llm.post_chat_with_rescue(
        {"model": "meta-direct/muse-ember-1.1", "messages": []}, settings=settings or _settings(),
        timeout=1, error_cls=RuntimeError, label="test", stage="resolve",
    )


def test_second_empty_reply_goes_once_to_the_fallback_model(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="brain.llm")
    sent = _empty_then(monkeypatch, "ok")
    assert llm.message_content(_ask_ember()) == "ok"
    assert sent == ["muse-ember-1.1", "muse-ember-1.1", "gpt-5-nano"]
    # The next passage still tries its own model first: an empty reply is not an outage.
    settings = _settings()
    account = llm._account(llm.META_BASE_URL, llm.meta_api_key(settings), settings)
    assert not llm.model_route_breaker_open(account, "muse-ember-1.1")
    record = json.loads(caplog.messages[0].split(" ", 1)[1])
    assert (record["finish_reason"], record["completion_tokens"], record["reasoning_tokens"]) == (
        "length", 900, 900,
    )


def test_fallback_model_that_is_also_empty_still_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _empty_then(monkeypatch, None)
    with pytest.raises(RuntimeError, match="no message content"):
        _ask_ember()
    assert len(sent) == 4


limits: list[int | None] = []  # each call's token limit in the last _efforts run


def _efforts(
    monkeypatch: pytest.MonkeyPatch, model: str, finish_reason: str = "length",
    second_status: int = 200, **params: Any,
) -> list[tuple[str, Any]]:
    """Each call's model and thinking effort when Muse Ember's replies are empty."""
    sent: list[tuple[str, Any]] = []
    limits.clear()

    def post(url: str, **kwargs: Any) -> httpx.Response:
        body = kwargs["json"]
        limits.append(body.get("max_tokens"))
        effort = body.get("reasoning_effort") or (body.get("reasoning") or {}).get("effort")
        sent.append((body["model"].rsplit("/", 1)[-1], effort))
        if len(sent) == 2 and second_status != 200:
            return httpx.Response(second_status, json={"error": {
                "message": "`reasoning_effort`: unknown variant", "type": "invalid_request_error",
            }})
        content = None if len(sent) <= 2 else "ok"
        return httpx.Response(200, json={
            "choices": [{"finish_reason": finish_reason, "message": {"content": content}}],
        })

    monkeypatch.setattr(llm.httpx, "post", post)
    reply = llm.post_chat_with_rescue(
        {"model": model, "messages": [], **params}, settings=_settings(),
        timeout=1, error_cls=RuntimeError, label="test", stage="resolve",
        fallback_model="straitly-direct/openai/gpt-5-nano",
    )
    assert llm.message_content(reply) == "ok"
    return sent


@pytest.mark.parametrize("model", ["meta-direct/muse-ember-1.1", "openrouter/meta/muse-ember-1.1"])
def test_second_try_thinks_less_when_thinking_used_the_whole_budget(
    monkeypatch: pytest.MonkeyPatch, model: str
) -> None:
    sent = _efforts(monkeypatch, model, reasoning={"effort": "low"}, max_tokens=16000)
    assert sent[:2] == [("muse-ember-1.1", "low"), ("muse-ember-1.1", "minimal")]
    assert limits[:2] == [16000, 16000]


def test_second_try_keeps_its_effort_otherwise(monkeypatch: pytest.MonkeyPatch) -> None:
    ember = "meta-direct/muse-ember-1.1"
    assert [e for _m, e in _efforts(monkeypatch, ember, "stop", max_tokens=16000)[:2]] == ["low", "low"]
    assert limits[:2] == [16000, 32000]
    high = _efforts(monkeypatch, ember, reasoning_effort="high")
    assert [e for _m, e in high[:2]] == ["high", "high"]
    # "minimal" is untested on Straitly, which serves the plain vendor name.
    straitly = _efforts(monkeypatch, "meta/muse-ember-1.1", reasoning={"effort": "low"})
    assert [e for _m, e in straitly[:2]] == ["low", "low"]


def test_refused_second_try_still_reaches_the_fallback_model(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _efforts(monkeypatch, "meta-direct/muse-ember-1.1", second_status=400)
    assert [m for m, _e in sent] == ["muse-ember-1.1", "muse-ember-1.1", "gpt-5-nano"]


def test_backup_is_not_held_to_the_first_models_copies(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[dict[str, Any]] = []

    def send(payload: dict[str, Any], **_k: Any) -> dict[str, Any]:
        sent.append(payload)
        if "deepseek" in payload["model"]:
            raise llm.mark_non_retryable(RuntimeError("HTTP 404"), error_code="http_404", provider="openrouter")
        return {"choices": [{"message": {"content": "{}"}}]}

    monkeypatch.setattr(llm, "_post_chat_to", send)
    llm.post_chat_with_rescue(
        {"model": "openrouter/deepseek/deepseek-v4.1-flash-1214",
         "provider": {"quantizations": ["fp8"], "zdr": True}},
        settings=_settings(), timeout=1, error_cls=RuntimeError, label="test", stage="resolve_match",
        fallback_model="meta-direct/muse-ember-1.1",
    )
    assert sent[0]["provider"] == {"quantizations": ["fp8"], "zdr": True}
    assert sent[-1]["model"] == "meta-direct/muse-ember-1.1"
    assert sent[-1]["provider"] == {"zdr": True}
