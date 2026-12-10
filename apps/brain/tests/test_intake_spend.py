"""#768 task 5: one intake run's AI spend (sorting plus extraction) holds to one cap."""

from __future__ import annotations

from typing import Any
from unittest.mock import Mock

import httpx

import pytest

from brain import decisions, llm, llm_batch
from brain.config import Settings
from brain.intake import gate, spend
from brain.llm_batch import BatchItem, BatchResult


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


def test_unpriced_model_has_no_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(url: str, timeout: float) -> _Resp:
        raise spend.httpx.ConnectError("offline")

    monkeypatch.setattr(spend.httpx, "get", _boom)
    assert spend.usd_per_token("vendor/unknown") is None


def test_run_budget_never_charges_past_the_cap() -> None:
    b = spend.RunBudget(1.0)
    assert b.try_charge(0.6)
    assert not b.try_charge(0.5)
    assert b.spent == pytest.approx(0.6)
    assert b.remaining == pytest.approx(0.4)


def test_batch_stops_reserving_at_the_cap() -> None:
    items = [BatchItem(f"t{i}", "word " * 200, max_output_tokens=1200) for i in range(10)]
    budget = spend.RunBudget(0.3)
    kept, left = gate._fit_batch_budget(
        "openai-direct/gpt-6-luna",
        items,
        lambda body: budget.try_charge(gate._request_cost(body, (1e-4, 0.0))),
    )

    assert 0 < len(kept) < 10
    assert left == 10 - len(kept)
    assert kept == items[:len(kept)]
    assert budget.spent <= budget.cap


def test_batch_of_2000_synthetic_threads_fits_within_five_dollars() -> None:
    items = [
        BatchItem(f"t{i}", "word " * 1500, max_output_tokens=gate.GATE_MAX_OUTPUT_TOKENS)
        for i in range(gate.GATE_MAX_THREADS_PER_RUN)
    ]
    budget = spend.RunBudget(5.0)
    _kept, left = gate._fit_batch_budget(
        "openai-direct/gpt-6-luna",
        items,
        lambda body: budget.try_charge(gate._request_cost(body, (1e-7, 5e-7))),
    )
    assert left == 0
    assert budget.spent < 5.0


@pytest.fixture
def one_candidate(monkeypatch: pytest.MonkeyPatch) -> Mock:
    candidate = {
        "origin": "email",
        "thread_key": "test-thread",
        "title": "QA check",
        "items": [{"author_ref": "employee@popcre.com", "body_text": "QA sign-off is required."}],
    }
    monkeypatch.setattr(gate, "_load_gate_candidates", lambda *args, **kwargs: [candidate])
    save = Mock()
    monkeypatch.setattr(gate, "_save_one", save)
    monkeypatch.setattr(gate, "gate_slices", list)
    return save


@pytest.mark.parametrize("cap", [1199.0, 1200.0, 3600.0])
def test_gate_reserves_malformed_reply_repair_separately(
    monkeypatch: pytest.MonkeyPatch, one_candidate: Mock, cap: float
) -> None:
    monkeypatch.setattr(gate, "stage_model", lambda *_: "openai-direct/gpt-6-luna")
    monkeypatch.setattr(gate, "usd_per_token", lambda _: (0.0, 1.0))
    post = Mock(return_value=httpx.Response(
        200, json={"choices": [{"message": {"content": "malformed"}}]}
    ))
    monkeypatch.setattr(llm.httpx, "post", post)
    monkeypatch.setattr(llm, "log_openrouter_call", Mock())
    budget = spend.RunBudget(cap)
    stats = gate.gate_pending_threads(
        Mock(),
        Settings(brain_openai_api_key="test-key", brain_intake_gate_flex=False),
        budget=budget,
    )
    limits = [call.kwargs["json"]["max_completion_tokens"] for call in post.call_args_list]
    assert limits == {1199.0: [], 1200.0: [1200], 3600.0: [1200, 2400]}[cap]
    assert budget.spent == sum(limits)
    assert stats["left_at_cap"] == (cap < 3600.0)
    one_candidate.assert_not_called()


def test_gate_reserves_ember_effective_output_limit(
    monkeypatch: pytest.MonkeyPatch, one_candidate: Mock,
) -> None:
    monkeypatch.setattr(gate, "stage_model", lambda *_: "meta-direct/muse-ember")
    monkeypatch.setattr(gate, "usd_per_token", lambda _: (0.0, 1.0))
    post = Mock()
    monkeypatch.setattr(llm.httpx, "post", post)
    budget = spend.RunBudget(15999)
    stats = gate.gate_pending_threads(
        Mock(), Settings(brain_meta_api_key="test-key"), budget=budget,
    )
    assert stats["left_at_cap"] == 1
    assert budget.spent == 0
    post.assert_not_called()
    one_candidate.assert_not_called()


def test_failed_batch_item_needs_another_reservation(
    monkeypatch: pytest.MonkeyPatch, one_candidate: Mock,
) -> None:
    monkeypatch.setattr(gate, "stage_model", lambda *_: "openai-direct/gpt-6-luna")
    monkeypatch.setattr(gate, "usd_per_token", lambda _: (0.0, 1.0))
    monkeypatch.setattr(gate, "BATCH_MIN_THREADS", 1)
    batch = Mock(return_value={"t0": BatchResult("t0", "error", None)})
    monkeypatch.setattr(gate, "submit_and_wait_batch", batch)
    post = Mock()
    monkeypatch.setattr(llm.httpx, "post", post)
    budget = spend.RunBudget(1200)
    stats = gate.gate_pending_threads(
        Mock(),
        Settings(brain_openai_api_key="test-key", brain_intake_gate_flex=False),
        budget=budget,
    )
    batch.assert_called_once()
    post.assert_not_called()
    assert budget.spent == 1200
    assert stats["left_at_cap"] == 1
    one_candidate.assert_not_called()


def test_gate_leaves_unpriced_threads_pending(
    monkeypatch: pytest.MonkeyPatch, one_candidate: Mock,
) -> None:
    monkeypatch.setattr(gate, "stage_model", lambda *_: "vendor/unpriced")
    monkeypatch.setattr(gate, "usd_per_token", lambda _: None)
    post = Mock()
    monkeypatch.setattr(llm.httpx, "post", post)
    budget = spend.RunBudget(5)
    stats = gate.gate_pending_threads(Mock(), Settings(), budget=budget)
    assert stats["left_unpriced"] == 1
    assert budget.spent == 0
    post.assert_not_called()
    one_candidate.assert_not_called()


def test_request_cost_bounds_unicode_input_and_chat_framing() -> None:
    body = {"messages": [{"role": "user", "content": "题🙂"}], "max_tokens": 1200}
    assert gate._request_cost(body, (1.0, 1.0)) > 1200 + len("题🙂".encode("utf-8"))


@pytest.mark.parametrize("flex", [False, True], ids=["decisions", "flex"])
def test_gate_reserves_transport_retries(
    monkeypatch: pytest.MonkeyPatch, one_candidate: Mock, flex: bool,
) -> None:
    model = "openai-direct/gpt-6-luna" if flex else "liquid/d1.3-ultra"
    monkeypatch.setattr(gate, "stage_model", lambda *_: model)
    monkeypatch.setattr(gate, "usd_per_token", lambda _: (1.0, 0.0))
    monkeypatch.setattr(gate, "_request_cost", lambda *_: 1.0)
    monkeypatch.setattr(decisions, "apply_to_payload", lambda payload, _: payload)
    monkeypatch.setattr(decisions, "log_openrouter_call", Mock())
    monkeypatch.setattr(llm_batch.time, "sleep", Mock())
    post = Mock(side_effect=httpx.ReadTimeout("the request may have been accepted"))
    monkeypatch.setattr(llm.httpx, "post", post)
    budget = spend.RunBudget(1.0)
    stats = gate.gate_pending_threads(
        Mock(),
        Settings(
            brain_decision_model=None if flex else model,
            brain_openai_api_key="test-key",
            openrouter_api_key="test-key",
            brain_intake_gate_flex=flex,
        ),
        budget=budget,
    )

    post.assert_called_once()
    assert budget.spent == 1.0
    assert stats["left_at_cap"] == 1
    one_candidate.assert_not_called()
