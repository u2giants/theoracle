"""Matching names on Gemini Decision 2 with its backups (Q215); no live calls, no database."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from brain import ai_cost, google_free, llm, provider_registry
from brain import decisions as dec_mod
from brain import seats as seats_mod
from brain.config import Settings, get_settings
from brain.resolve import match_decision
from brain.resolve import resolve as resolve_mod

GEMINI = "openrouter/google/gemini-decision-2"
DEEPSEEK = "openrouter/deepseek/deepseek-v4.1-flash-1214"
EMBER = "meta-direct/muse-ember-1.1"
QUESTION = match_decision.MatchQuestion(
    mention={"name": "Acme", "type": "Vendor", "quote": "Acme ships", "source_title": "Note"},
    candidates=[
        {"id": "id-1", "canonical_name": "Acme Ltd", "description": "A factory.", "sample_quotes": ["x"]},
        {"id": "id-2", "canonical_name": "Acorn", "description": "", "sample_quotes": []},
    ],
)
FRESH = [resolve_mod.Candidate("id-1", "Acme Ltd", None, 0.9), resolve_mod.Candidate("id-2", "Acorn", None, 0.8)]


@pytest.fixture(scope="session", autouse=True)
def _brain_env() -> None:
    """No database needed."""


@pytest.fixture(autouse=True)
def _clean_cmap() -> None:
    """Nothing here truncates tables."""


@pytest.fixture(autouse=True)
def _quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: [])
    monkeypatch.setattr(llm, "report_observation", lambda **_k: None)
    monkeypatch.setattr(dec_mod.time, "sleep", lambda _s: None)
    monkeypatch.setattr(dec_mod, "billing_recovered", lambda _p: None)
    monkeypatch.setattr(seats_mod, "_effective_seats", lambda _s: {"resolve": EMBER, "resolve_match": GEMINI})
    monkeypatch.setattr(seats_mod, "_shared_ai_seats", lambda _s: {})
    monkeypatch.setattr(llm, "has_provider_key", lambda _m, _s: True)
    monkeypatch.setattr(ai_cost, "_start_flusher", lambda: None)
    monkeypatch.setattr(google_free, "_paused_until", 0.0)
    ai_cost._totals.clear()


def _settings(**changes: Any) -> Settings:
    return get_settings().model_copy(update={"openrouter_api_key": "or-test", **changes})


def _reply(url: str, status: int, body: Any) -> httpx.Response:
    return httpx.Response(status, json=body, request=httpx.Request("POST", url))


def _says(chances: dict[str, float], **usage: Any) -> dict[str, Any]:
    return {"answers": {"same": {"type": "choice", "probabilities": chances}}, "usage": usage}


def _paid(monkeypatch: pytest.MonkeyPatch, status: int, body: Any) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    def post(url: str, *, json: dict[str, Any], **_k: Any) -> httpx.Response:
        sent.append(json)
        return _reply(url, status, body)

    monkeypatch.setattr(dec_mod.httpx, "post", post)
    return sent


@pytest.mark.parametrize(
    ("chances", "joined", "reason"),
    [
        ({"none": 0.1, "c1": 0.9, "c2": 0.0}, "id-1", "the same thing as Acme Ltd, 90% sure"),
        ({"none": 0.1, "c1": 0.75, "c2": 0.15}, "id-1", "the same thing as Acme Ltd, 90% sure"),
        ({"none": 0.11, "c1": 0.89, "c2": 0.0}, None, "unsure, perhaps Acme Ltd, 89% sure"),
        # One thing listed twice: the shares count together and the pair is noted.
        ({"none": 0.05, "c1": 0.35, "c2": 0.6}, "id-2", "the same thing as Acorn, 95% sure; possible double: id-2 id-1"),
        ({"none": 0.2, "c1": 0.5, "c2": 0.3}, None, "unsure, perhaps Acme Ltd, 80% sure; possible double: id-1 id-2"),
        ({"none": 0.45, "c1": 0.3, "c2": 0.25}, None, "unsure, perhaps Acme Ltd, 55% sure"),
        ({"none": 0.9, "c1": 0.05, "c2": 0.05}, None, "none of these, 90% sure"),
    ],
)
def test_gemini_joins_only_when_sure_enough(
    monkeypatch: pytest.MonkeyPatch, chances: dict[str, float], joined: str | None, reason: str
) -> None:
    sent = _paid(monkeypatch, 200, _says(chances, input_tokens=1400, cost=0.00014))
    frontier = resolve_mod._Frontier(_settings())
    verdict = frontier.judge(QUESTION)

    assert resolve_mod._chosen(verdict, FRESH) == (joined, f"gemini-decision-2: {reason}")
    assert [body["model"] for body in sent] == ["google/gemini-decision-2"]
    assert set(sent[0]["questions"]["same"]["criteria"]) == {"none", "c1", "c2"}
    assert frontier.usage == {"frontier_calls": 1, "frontier_tokens": 1400}
    ((key, total),) = ai_cost._totals.items()
    assert (key.stage, key.model, key.provider) == ("resolve_match", "google/gemini-decision-2", "openrouter")
    assert total.usd == pytest.approx(0.00014)


def test_the_cutoff_is_a_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    _paid(monkeypatch, 200, _says({"none": 0.4, "c1": 0.6}))
    loose = resolve_mod._Frontier(_settings(brain_match_min_confidence=0.55)).judge(QUESTION)
    assert resolve_mod._chosen(loose, FRESH)[0] == "id-1"


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (400, {"error": "refused"}),
        (402, {"error": "no credit"}),
        (503, {"error": "down"}),
        (200, {"answers": {}}),
        (200, _says({"c9": 1.0})),
        (200, _says({})),
    ],
)
def test_deepseek_then_ember_stand_in(monkeypatch: pytest.MonkeyPatch, status: int, body: Any) -> None:
    monkeypatch.setattr(dec_mod, "report_billing_refusal", lambda *_a, **_k: None)
    _paid(monkeypatch, status, body)
    asked: list[str] = []

    def chat(payload: dict[str, Any], **_k: Any) -> dict[str, Any]:
        asked.append(payload["model"])
        if "deepseek" in payload["model"]:
            assert payload["provider"] == {"quantizations": ["fp8"], "zdr": True}
            raise llm.mark_non_retryable(resolve_mod.ResolveError("HTTP 404"), error_code="http_404")
        return {"choices": [{"message": {"content": '{"same_as": "id-2", "confidence": 0.9}'}}]}

    monkeypatch.setattr(llm, "_post_chat_to", chat)
    monkeypatch.setattr(llm, "provider_chain", lambda _m, _s: [(llm.OPENROUTER_BASE_URL, "k")])
    monkeypatch.setattr("brain.route_guard.active_guard", lambda *_a: None)
    monkeypatch.setattr("brain.route_guard.is_guardable_rejection", lambda _e: (False, ""))
    monkeypatch.setattr("brain.route_guard.billing_recovered", lambda _p: None)
    frontier = resolve_mod._Frontier(_settings())
    verdict = frontier.judge(QUESTION)

    assert asked == [DEEPSEEK, EMBER]
    assert resolve_mod._chosen(verdict, FRESH)[0] == "id-2"
    assert frontier.usage["frontier_calls"] == 1


def _free(monkeypatch: pytest.MonkeyPatch, status: int, body: Any, *, room: bool = True) -> list[Any]:
    """Free channel with a key; ``dec_mod.httpx`` is the same module, so one fake serves both."""
    sent: list[Any] = []

    def post(url: str, *, json: dict[str, Any], **_k: Any) -> httpx.Response:
        sent.append(url)
        if url == google_free.URL:
            assert json["model"] == "gemini-decision-2" and "input" in json
            return _reply(url, status, body)
        return _reply(url, 200, _says({"none": 0.0, "c2": 1.0}, cost=0.0001, input_tokens=9))

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(google_free, "google_free_api_key", lambda _s: "free-key")
    monkeypatch.setattr(google_free, "_take", lambda _l, _t: room)
    return sent


def test_free_channel_is_on_by_default_and_can_be_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _free(monkeypatch, 200, _says({"c1": 1.0}))
    resolve_mod._Frontier(_settings()).judge(QUESTION)
    assert sent == [google_free.URL]

    sent_off = _free(monkeypatch, 200, _says({"c1": 1.0}))
    resolve_mod._Frontier(_settings(brain_google_free_daily_calls=0)).judge(QUESTION)
    assert sent_off == [dec_mod.OPENROUTER_DECISIONS_URL]


def test_free_answer_costs_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _free(monkeypatch, 200, _says({"none": 0.1, "c1": 0.9}, total_input_tokens=1500))
    verdict = resolve_mod._Frontier(_settings(brain_google_free_daily_calls=10_000)).judge(QUESTION)
    assert sent == [google_free.URL]
    assert resolve_mod._chosen(verdict, FRESH)[0] == "id-1"
    ((key, total),) = ai_cost._totals.items()
    assert (key.stage, key.provider, total.input_tokens) == ("resolve_match", "google-free", 1500)
    assert (total.usd, total.unpriced_calls, total.pending_calls) == (0.0, 0, 0)


@pytest.mark.parametrize("status", [400, 403, 429, 500])
def test_a_free_refusal_is_answered_by_the_paid_route(monkeypatch: pytest.MonkeyPatch, status: int) -> None:
    sent = _free(monkeypatch, status, {"error": {"status": "RESOURCE_EXHAUSTED"}})
    verdict = resolve_mod._Frontier(_settings(brain_google_free_daily_calls=10_000)).judge(QUESTION)
    assert sent == [google_free.URL, dec_mod.OPENROUTER_DECISIONS_URL]
    assert resolve_mod._chosen(verdict, FRESH)[0] == "id-2"
    paused = google_free._paused_until > google_free.time.monotonic()
    assert paused is (status in (403, 429))


def test_overflow_is_paid(monkeypatch: pytest.MonkeyPatch) -> None:
    sent = _free(monkeypatch, 200, _says({"c1": 1.0}), room=False)
    resolve_mod._Frontier(_settings(brain_google_free_daily_calls=10_000)).judge(QUESTION)
    assert sent == [dec_mod.OPENROUTER_DECISIONS_URL]


def test_a_used_up_day_waits_for_midnight_pacific() -> None:
    reply = _reply(google_free.URL, 429, {"error": {"details": [{"quotaId": "RequestsPerDayPerProject"}]}})
    assert 0 < google_free._refusal_pause(reply) <= 25 * 3600
    assert google_free._refusal_pause(_reply(google_free.URL, 429, {"error": {}})) == 60.0
