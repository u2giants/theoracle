"""#768 task 5: one intake run's AI spend (sorting plus extraction) holds to one cap."""

from __future__ import annotations

from typing import Any

import pytest

from brain.intake import gate, spend


@pytest.fixture(scope="session", autouse=True)
def _brain_env() -> None:
    """No database needed."""


@pytest.fixture(autouse=True)
def _clean_cmap() -> None:
    """Nothing here truncates tables."""


@pytest.fixture(autouse=True)
def _no_price_cache() -> None:
    spend._cache.clear()


def test_price_key_maps_direct_routes_to_the_catalog_id() -> None:
    assert spend.price_key("openai-direct/gpt-6-luna") == "openai/gpt-6-luna"
    assert spend.price_key("openai-api/gpt-6-luna:flex") == "openai/gpt-6-luna"
    assert spend.price_key("liquid/d1.3-ultra") == "liquid/d1.3-ultra"


class _Resp:
    def __init__(self, body: dict[str, Any]) -> None:
        self._body = body

    def raise_for_status(self) -> None:
        return None

    def json(self) -> dict[str, Any]:
        return self._body


def test_usd_per_token_uses_highest_listed_endpoint_and_caches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def _get(url: str, timeout: float) -> _Resp:
        calls.append(url)
        return _Resp(
            {
                "data": {
                    "endpoints": [
                        {"pricing": {"prompt": "0.0000001", "completion": "0.0000005"}},
                        {"pricing": {"prompt": "0.0000002", "completion": "0.0000004"}},
                        {"pricing": {}},
                    ]
                }
            }
        )

    monkeypatch.setattr(spend.httpx, "get", _get)
    assert spend.usd_per_token("openai-direct/gpt-6-luna") == (2e-7, 5e-7)
    assert spend.usd_per_token("openai/gpt-6-luna") == (2e-7, 5e-7)
    assert calls == ["https://openrouter.ai/api/v1/models/openai/gpt-6-luna/endpoints"]


def test_unpriced_model_uses_the_conservative_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(url: str, timeout: float) -> _Resp:
        raise spend.httpx.ConnectError("offline")

    monkeypatch.setattr(spend.httpx, "get", _boom)
    assert spend.usd_per_token("vendor/unknown") == spend.FALLBACK_USD_PER_TOKEN


def test_run_budget_never_charges_past_the_cap() -> None:
    b = spend.RunBudget(1.0)
    assert b.try_charge(0.6)
    assert not b.try_charge(0.5)
    assert b.spent == pytest.approx(0.6)
    assert b.remaining == pytest.approx(0.4)


def _prepared(n: int, words: int = 200) -> list[Any]:
    text = " ".join(["word"] * words)
    return [
        (f"t{i}", {"origin": "email"}, {"origin": "email"}, [text], "")
        for i in range(n)
    ]


def test_gate_stops_sending_at_the_cap_and_leaves_the_rest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(gate, "usd_per_token", lambda model: (1e-4, 0.0))
    budget = spend.RunBudget(0.3)
    kept, usd, left = gate._fit_budget(_prepared(10), "liquid/d1.3-ultra", True, budget)
    assert 0 < len(kept) < 10
    assert left == 10 - len(kept)
    assert usd == pytest.approx(budget.spent, abs=1e-4)
    assert budget.spent <= 0.3
    # The threads sent are the first ones, in order; the rest stay pending.
    assert [k[0] for k in kept] == [f"t{i}" for i in range(len(kept))]


def test_normal_run_fits_well_inside_five_dollars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At today's GPT-6 Luna list price a full 2,000-thread sort costs well under $5."""
    monkeypatch.setattr(gate, "usd_per_token", lambda model: (1e-7, 5e-7))
    budget = spend.RunBudget(5.0)
    kept, usd, left = gate._fit_budget(
        _prepared(gate.GATE_MAX_THREADS_PER_RUN, words=1500),
        "openai-direct/gpt-6-luna",
        False,
        budget,
    )
    assert left == 0
    assert usd < 2.5
