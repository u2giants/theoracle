"""Per-stage model seats chosen on the admin page override the env seats."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from conftest import TEST_TOKEN
from fastapi.testclient import TestClient

from brain.config import get_settings
from brain.resolve.resolve import _Frontier
from brain.seats import STAGES, seat_report, stage_model


@pytest.fixture()
def env_seats(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("BRAIN_FRONTIER_MODEL", "test/frontier")
    monkeypatch.setenv("BRAIN_CHAT_MODEL", "test/chat")
    monkeypatch.delenv("BRAIN_EVAL_MODEL", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_env_seats_apply_without_page_choices(env_seats: None) -> None:
    settings = get_settings()
    assert stage_model(settings, "relations") == "test/frontier"
    assert stage_model(settings, "answer") == "test/chat"
    assert stage_model(settings, "grade") == "test/frontier"


def test_unknown_stage_is_rejected(env_seats: None) -> None:
    with pytest.raises(ValueError):
        stage_model(get_settings(), "nonsense")


def test_page_seat_overrides_one_stage_only(
    client: TestClient, env_seats: None, admin_headers: dict[str, str]
) -> None:
    response = client.put(
        "/models/reports", json={"model": "test/reports"}, headers=admin_headers
    )
    assert response.status_code == 200
    assert response.json()["reembed_queued"] is False
    settings = get_settings()
    assert stage_model(settings, "reports") == "test/reports"
    assert stage_model(settings, "resolve") == "test/frontier"

    body = client.get("/models", headers={"x-brain-token": TEST_TOKEN}).json()
    assert body["models"]["reports"] == "test/reports"
    assert body["models"]["resolve"] == "test/frontier"
    assert body["seats"]["reports"]["source"] == "page"
    assert body["seats"]["resolve"]["source"] == "env"
    assert set(body["seats"]) == set(STAGES)


def test_frontier_client_calls_its_own_stage_seat(
    client: TestClient,
    env_seats: None,
    admin_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from brain.resolve import resolve as resolve_mod

    client.put(
        "/models/recommend", json={"model": "test/recommend"}, headers=admin_headers
    )
    seen: list[str | None] = []

    def fake(
        messages: list[dict[str, Any]], settings: Any, max_tokens: int = 4000
    ) -> dict[str, Any]:
        del messages
        seen.append(settings.brain_frontier_model)
        return {
            "choices": [{"message": {"content": "{}"}}],
            "usage": {"total_tokens": 1},
        }

    monkeypatch.setattr(resolve_mod, "_post_chat", fake)
    _Frontier(get_settings(), "recommend").ask("x")
    _Frontier(get_settings()).ask("x")
    assert seen == ["test/recommend", "test/frontier"]


def test_changing_embeddings_queues_a_reembed(
    client: TestClient, env_seats: None, admin_headers: dict[str, str], db: Any
) -> None:
    response = client.put(
        "/models/embed", json={"model": "test/embed-2"}, headers=admin_headers
    )
    assert response.json()["reembed_queued"] is True
    kinds = [row[0] for row in db.execute("SELECT kind FROM cmap.job").fetchall()]
    assert kinds == ["reembed"]


def test_seating_needs_an_admin(
    client: TestClient, env_seats: None, user_headers: dict[str, str]
) -> None:
    response = client.put("/models/answer", json={"model": "x/y"}, headers=user_headers)
    assert response.status_code == 403


def test_unknown_stage_put_is_404(
    client: TestClient, env_seats: None, admin_headers: dict[str, str]
) -> None:
    response = client.put(
        "/models/nonsense", json={"model": "x/y"}, headers=admin_headers
    )
    assert response.status_code == 404


# --- #359 review findings -------------------------------------------------


def test_embed_seat_rolls_back_when_reembed_job_insert_fails(
    client: TestClient,
    env_seats: None,
    admin_headers: dict[str, str],
    db: Any,
) -> None:
    """Finding 2: the seat and its reembed job are one transaction."""
    db.execute(
        "ALTER TABLE cmap.job ADD CONSTRAINT t359_no_reembed CHECK (kind <> 'reembed')"
    )
    db.commit()
    try:
        failing = TestClient(client.app, raise_server_exceptions=False)
        response = failing.put(
            "/models/embed", json={"model": "test/embed-2"}, headers=admin_headers
        )
        assert response.status_code == 500
        assert db.execute("SELECT count(*) FROM cmap.model_seat").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM cmap.job").fetchone()[0] == 0
    finally:
        db.execute("ALTER TABLE cmap.job DROP CONSTRAINT t359_no_reembed")
        db.commit()


def test_seat_read_failure_is_not_cached_as_no_seats(
    client: TestClient,
    env_seats: None,
    admin_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding 4: a DB blip keeps the last good seats and is retried, not cached."""
    from brain import seats as seats_mod

    client.put("/models/reports", json={"model": "test/reports"}, headers=admin_headers)
    settings = get_settings()
    assert stage_model(settings, "reports") == "test/reports"  # cached now

    real_pool = seats_mod.get_pool

    class Broken:
        def connection(self) -> Any:
            raise RuntimeError("db blip")

    monkeypatch.setattr(seats_mod, "_cache_at", 0.0)  # expire the cache
    monkeypatch.setattr(seats_mod, "get_pool", lambda: Broken())
    assert stage_model(settings, "reports") == "test/reports"  # last good seat
    assert seats_mod._cache_at == 0.0  # the failure was not cached

    monkeypatch.setattr(seats_mod, "get_pool", real_pool)
    assert stage_model(settings, "reports") == "test/reports"
    assert seats_mod._cache_at > 0.0


def test_relations_messages_seat_is_independent_of_document_relations(
    client: TestClient,
    env_seats: None,
    admin_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Message-intake relations (#607) can be seated without changing document relations."""
    from brain.seats import message_relations_chosen

    monkeypatch.delenv("BRAIN_MESSAGE_RELATIONS_MODEL", raising=False)
    get_settings.cache_clear()
    assert message_relations_chosen(get_settings()) is False
    assert stage_model(get_settings(), "relations_messages") == "test/frontier"

    monkeypatch.setenv("BRAIN_MESSAGE_RELATIONS_MODEL", "test/msg-env")
    get_settings.cache_clear()
    assert message_relations_chosen(get_settings()) is True
    assert stage_model(get_settings(), "relations_messages") == "test/msg-env"
    assert stage_model(get_settings(), "relations") == "test/frontier"

    resp = client.put(
        "/models/relations_messages",
        json={"model": "test/msg-seat"},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    assert stage_model(get_settings(), "relations_messages") == "test/msg-seat"
    assert stage_model(get_settings(), "relations") == "test/frontier"
    body = client.get("/models", headers={"x-brain-token": TEST_TOKEN}).json()
    assert body["models"]["relations_messages"] == "test/msg-seat"
    assert body["models"]["relations"] == "test/frontier"


def test_seat_report_matches_stage_model_for_relations_messages(
    client: TestClient,
    env_seats: None,
    admin_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#675 (b): seat_report['relations_messages'] stays aligned with stage_model."""
    monkeypatch.delenv("BRAIN_MESSAGE_RELATIONS_MODEL", raising=False)
    get_settings.cache_clear()

    # Fallback to relations page seat when relations_messages and its env var are unset.
    resp = client.put(
        "/models/relations", json={"model": "test/rel-page"}, headers=admin_headers
    )
    assert resp.status_code == 200
    settings = get_settings()
    report = seat_report(settings)["relations_messages"]
    assert report["model"] == stage_model(settings, "relations_messages") == "test/rel-page"
    assert report["source"] == "page"

    # Dedicated env var beats the relations page fallback and reports source="env".
    monkeypatch.setenv("BRAIN_MESSAGE_RELATIONS_MODEL", "test/msg-env")
    get_settings.cache_clear()
    settings = get_settings()
    report = seat_report(settings)["relations_messages"]
    assert report["model"] == stage_model(settings, "relations_messages") == "test/msg-env"
    assert report["source"] == "env"

    # Dedicated relations_messages page seat wins over both.
    resp = client.put(
        "/models/relations_messages",
        json={"model": "test/msg-page"},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    settings = get_settings()
    report = seat_report(settings)["relations_messages"]
    assert report["model"] == stage_model(settings, "relations_messages") == "test/msg-page"
    assert report["source"] == "page"


def test_intake_gate_seat_precedence_and_report_alignment(
    client: TestClient,
    env_seats: None,
    admin_headers: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """intake_gate resolves page > BRAIN_INTAKE_GATE_MODEL > relations_messages > frontier."""
    monkeypatch.delenv("BRAIN_INTAKE_GATE_MODEL", raising=False)
    monkeypatch.delenv("BRAIN_MESSAGE_RELATIONS_MODEL", raising=False)
    get_settings.cache_clear()
    settings = get_settings()
    assert stage_model(settings, "intake_gate") == "test/frontier"
    assert seat_report(settings)["intake_gate"]["source"] == "env"

    monkeypatch.setenv("BRAIN_INTAKE_GATE_MODEL", "test/gate-env")
    get_settings.cache_clear()
    settings = get_settings()
    assert stage_model(settings, "intake_gate") == "test/gate-env"
    assert seat_report(settings)["intake_gate"]["source"] == "env"

    resp = client.put(
        "/models/intake_gate", json={"model": "test/gate-page"}, headers=admin_headers
    )
    assert resp.status_code == 200
    settings = get_settings()
    report = seat_report(settings)["intake_gate"]
    assert report["model"] == stage_model(settings, "intake_gate") == "test/gate-page"
    assert report["source"] == "page"


def test_shared_ai_seats_override_page_and_env_seats(
    env_seats: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from brain import seats as seats_mod

    seats_mod.clear_cache()
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-service-role-key")
    get_settings.cache_clear()

    monkeypatch.setattr(seats_mod, "_db_seats", lambda: {"reports": "test/reports-page", "resolve": "test/resolve-page"})
    monkeypatch.setattr(
        seats_mod,
        "_fetch_shared_ai_payload",
        lambda url, key: {"assignments": [{"feature_key": "reports", "primary_model": "shared/reports"}]},
    )
    try:
        settings = get_settings()
        assert stage_model(settings, "reports") == "shared/reports"
        assert stage_model(settings, "resolve") == "test/resolve-page"
    finally:
        seats_mod.clear_cache()


def test_shared_ai_seats_keep_last_good_on_transient_failure(
    env_seats: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from brain import seats as seats_mod

    seats_mod.clear_cache()
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-service-role-key")
    get_settings.cache_clear()

    monkeypatch.setattr(
        seats_mod,
        "_fetch_shared_ai_payload",
        lambda url, key: {"assignments": [{"feature_key": "reports", "primary_model": "shared/reports"}]},
    )
    settings = get_settings()
    assert stage_model(settings, "reports") == "shared/reports"

    monkeypatch.setattr(seats_mod, "_shared_next_attempt_at", 0.0)
    monkeypatch.setattr(seats_mod, "_shared_cache_at", 0.0)

    def _boom(url: str, key: str) -> dict[str, Any]:
        raise RuntimeError("timeout")

    monkeypatch.setattr(seats_mod, "_fetch_shared_ai_payload", _boom)
    try:
        assert stage_model(settings, "reports") == "shared/reports"
    finally:
        seats_mod.clear_cache()


def test_a_change_in_pop_admin_arrives_within_five_minutes(
    env_seats: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A new route waited up to an hour for a restart on 2026-12-25 (#1922)."""
    from brain import seats as seats_mod

    seats_mod.clear_cache()
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-service-role-key")
    get_settings.cache_clear()
    clock = [1000.0]
    monkeypatch.setattr(seats_mod.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(seats_mod, "_db_seats", lambda: {})
    page: dict[str, Any] = {
        "assignments": [{"feature_key": "reports", "primary_model": "shared/v1"}],
        "provider_rules": [],
        "model_routes": [],
    }
    down = [False]

    def read(_url: str, _key: str) -> dict[str, Any]:
        if down[0]:
            raise OSError("no connection")
        return page

    monkeypatch.setattr(seats_mod, "_fetch_shared_ai_payload", read)
    settings = get_settings()
    try:
        assert stage_model(settings, "reports") == "shared/v1"
        page["assignments"] = [{"feature_key": "reports", "primary_model": "shared/v2"}]
        page["model_routes"] = [
            {"model_id": "muse-ember-1.1", "provider_endpoint": "meta-direct", "fallback_endpoint": "openrouter"}
        ]
        clock[0] += 301.0
        assert stage_model(settings, "reports") == "shared/v2"
        assert seats_mod.shared_model_fallbacks(settings)["muse-ember-1.1"] == "openrouter"
        # A failed read keeps the last good copy, routes included.
        down[0] = True
        clock[0] += 301.0
        assert stage_model(settings, "reports") == "shared/v2"
        assert seats_mod.shared_model_fallbacks(settings)["muse-ember-1.1"] == "openrouter"
    finally:
        seats_mod.clear_cache()


def test_shared_ai_partial_snapshot_uses_retry_ttl(
    env_seats: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Partial shared snapshots retry in 60s rather than freezing stale state for the full time."""
    from brain import seats as seats_mod

    seats_mod.clear_cache()
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-service-role-key")
    get_settings.cache_clear()

    clock = [1000.0]
    monkeypatch.setattr(seats_mod.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(seats_mod, "_db_seats", lambda: {})

    rule_v1 = {"model_id": "anthropic/test", "provider_slug": "p1", "task_scope": "text", "status": "block"}
    rule_v2 = {"model_id": "anthropic/test", "provider_slug": "p2", "task_scope": "text", "status": "block"}
    responses = iter(
        [
            {"assignments": [{"feature_key": "reports", "primary_model": "shared/v1"}], "provider_rules": [rule_v1]},
            {"provider_rules": []},
            {"assignments": [{"feature_key": "reports", "primary_model": "shared/v2"}]},
            {"assignments": [{"feature_key": "reports", "primary_model": "shared/v2"}], "provider_rules": [rule_v2]},
        ]
    )
    monkeypatch.setattr(seats_mod, "_fetch_shared_ai_payload", lambda url, key: next(responses))
    settings = get_settings()
    try:
        assert stage_model(settings, "reports") == "shared/v1"
        assert seats_mod._shared_next_attempt_at == pytest.approx(1000.0 + seats_mod._SHARED_CACHE_SECONDS)

        # After full TTL expires, a rules-only snapshot keeps shared/v1 but only caches for 60s.
        clock[0] += seats_mod._SHARED_CACHE_SECONDS + 1.0
        assert stage_model(settings, "reports") == "shared/v1"
        assert seats_mod.shared_provider_rules(settings) == []
        assert seats_mod._shared_next_attempt_at == pytest.approx(clock[0] + seats_mod._SHARED_ERROR_RETRY_SECONDS)

        # Within 60s it stays cached; after 61s it retries and picks up shared/v2 (assignments-only).
        clock[0] += 30.0
        assert stage_model(settings, "reports") == "shared/v1"
        clock[0] += 31.0
        assert stage_model(settings, "reports") == "shared/v2"
        assert seats_mod._shared_next_attempt_at == pytest.approx(clock[0] + seats_mod._SHARED_ERROR_RETRY_SECONDS)

        # After another 61s it retries and picks up the complete snapshot with rule_v2 for the full time.
        clock[0] += 61.0
        assert seats_mod.shared_provider_rules(settings) == [rule_v2]
        assert seats_mod._shared_next_attempt_at == pytest.approx(clock[0] + seats_mod._SHARED_CACHE_SECONDS)
    finally:
        seats_mod.clear_cache()


def test_muse_ember_sub_seats_fallback_and_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sub-seats inherit answer/converse by default and override independently."""
    from brain import seats as seats_mod
    from brain.config import Settings

    settings = Settings(
        _env_file=None,
        brain_chat_model="anthropic/claude-haiku-5.5",
        brain_frontier_model="openai/gpt-6-luna",
    )
    seats_mod.clear_cache()
    try:
        # 1. With only parent seats configured, sub-seats inherit their parent.
        monkeypatch.setattr(
            seats_mod,
            "_db_seats",
            lambda: {
                "answer": "anthropic/claude-opus-5.5",
                "converse": "anthropic/claude-sonnet-5.5",
            },
        )
        assert stage_model(settings, "answer_global") == "anthropic/claude-opus-5.5"
        assert stage_model(settings, "interview_helper") == "anthropic/claude-opus-5.5"
        assert stage_model(settings, "interview_clarify") == "anthropic/claude-sonnet-5.5"

        # 2. When no DB seat exists at all, env chat model backs all five chat stages.
        seats_mod.clear_cache()
        monkeypatch.setattr(seats_mod, "_db_seats", lambda: {})
        for st in (
            "answer",
            "answer_global",
            "interview_helper",
            "converse",
            "interview_clarify",
        ):
            assert stage_model(settings, st) == "anthropic/claude-haiku-5.5"

        # 3. With Ember sub-seats configured, local answer and clarify stay on Haiku.
        seats_mod.clear_cache()
        monkeypatch.setattr(
            seats_mod,
            "_db_seats",
            lambda: {
                "answer": "anthropic/claude-haiku-5.5",
                "answer_global": "meta-model-api/muse-ember-1.1",
                "interview_helper": "meta-model-api/muse-ember-1.1",
                "converse": "meta-model-api/muse-ember-1.1",
                "interview_clarify": "anthropic/claude-haiku-5.5",
            },
        )
        assert stage_model(settings, "answer") == "anthropic/claude-haiku-5.5"
        assert stage_model(settings, "answer_global") == "meta-model-api/muse-ember-1.1"
        assert stage_model(settings, "interview_helper") == "meta-model-api/muse-ember-1.1"
        assert stage_model(settings, "converse") == "meta-model-api/muse-ember-1.1"
        assert stage_model(settings, "interview_clarify") == "anthropic/claude-haiku-5.5"
    finally:
        seats_mod.clear_cache()



def test_frontier_sends_its_own_stage(monkeypatch: pytest.MonkeyPatch) -> None:
    """A refused report or recommendation must use that job's backup (#2101)."""
    from brain import llm
    from brain.resolve import resolve as resolve_mod

    sent: list[tuple[str, str]] = []

    def record(payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        sent.append((payload["model"], kwargs["stage"]))
        return {"choices": [{"message": {"content": "{}"}}]}

    monkeypatch.setattr(resolve_mod, "stage_model", lambda _s, stage: f"test/{stage}")
    monkeypatch.setattr(llm, "post_chat_with_rescue", record)
    settings = get_settings()
    reports = _Frontier(settings, "reports")
    reports.ask("x")
    _Frontier(settings, "recommend").ask("x")
    _Frontier(settings).ask("x")
    reports.ask("x")
    assert sent == [
        ("test/reports", "reports"),
        ("test/recommend", "recommend"),
        ("test/resolve", "resolve"),
        ("test/reports", "reports"),
    ]


def test_matching_names_has_its_own_seat(monkeypatch: pytest.MonkeyPatch) -> None:
    """Matching asks its own model; an empty seat uses the describing model (Q208)."""
    from brain import llm
    from brain import seats as seats_mod
    from brain.resolve import resolve as resolve_mod

    deepseek = "openrouter/deepseek/deepseek-v4.1-flash-1214"
    page = {"resolve": "meta-direct/muse-ember-1.1"}
    sent: list[tuple[str, dict[str, Any]]] = []

    def record(payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        sent.append((kwargs["stage"], payload))
        return {"choices": [{"message": {"content": "{}"}}]}

    monkeypatch.setattr(seats_mod, "_effective_seats", lambda _s: dict(page))
    monkeypatch.setattr(llm, "post_chat_with_rescue", record)
    frontier = resolve_mod._Frontier(get_settings())
    question = resolve_mod.MatchQuestion(mention={}, candidates=[])
    frontier.judge(question)
    page["resolve_match"] = deepseek
    frontier.judge(question)
    frontier.ask("x")

    assert [(stage, payload["model"]) for stage, payload in sent] == [
        ("resolve_match", "meta-direct/muse-ember-1.1"),
        ("resolve_match", deepseek),
        ("resolve", "meta-direct/muse-ember-1.1"),
    ]
    assert "provider" not in sent[0][1]
    assert sent[1][1]["provider"] == {"quantizations": ["fp8"], "zdr": True}
    assert sent[1][1]["reasoning"] == {"effort": "low"}
    assert "provider" not in sent[2][1]

    monkeypatch.setattr(seats_mod, "_shared_ai_seats", lambda _s: {})
    monkeypatch.setattr(llm, "has_provider_key", lambda _m, _s: True)
    assert (
        seats_mod.stage_fallback_model(get_settings(), "resolve_match", primary_model=deepseek)
        == "meta-direct/muse-ember-1.1"
    )


def test_empty_matching_seat_follows_resolve_on_the_shared_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from brain import seats as seats_mod

    monkeypatch.setattr(seats_mod, "screen_only", lambda _s: True)
    seats = {"resolve": "shared/describe"}
    assert seats_mod._resolve_stage(get_settings(), "resolve_match", seats) == ("shared/describe", "page")
    seats["resolve_match"] = "shared/match"
    assert seats_mod._resolve_stage(get_settings(), "resolve_match", seats) == ("shared/match", "page")
