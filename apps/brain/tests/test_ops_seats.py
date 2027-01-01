"""Stage 7B.3 uses the 15-seat POP Admin AI Settings contract (#1363)."""

from collections.abc import Iterator
from functools import partial
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from brain import seats
from brain.api.models import SeatBody, put_model
from brain.config import Settings
from ops.seats import (
    OPS_V4_SEAT_KEYS,
    OpsSeatSpec,
    assert_zero_hardcoded_models,
    resolve_all_ops_seats,
    resolve_ops_seat,
)

# central_admin#45, scripts/seed-ai-features.mjs and server/src/oracle-feature-models.ts.
EXPECTED_CATEGORIES = {
    "ops_triage": "decision_first",
    "ops_attachment_gate": "decision_first",
    "ops_private_papers": "decision_first",
    "ops_meeting_fluff": "decision_first",
    "ops_question_route": "decision_first",
    "ops_extract": "head_to_head",
    "ops_blind_verify": "head_to_head",
    "ops_private_cut": "head_to_head",
    "ops_credential_screen": "head_to_head",
    "ops_rerank": "head_to_head",
    "ops_answer": "head_to_head",
    "ops_eval_grade": "head_to_head",
    "ops_vision_standard": "specialized",
    "ops_vision_diagram": "specialized",
    "ops_embed": "specialized",
}
TEST_DSN = "postgresql://fixture.invalid/shared"


@pytest.fixture(autouse=True)
def clean_seat_caches() -> Iterator[None]:
    seats.clear_cache()
    yield
    seats.clear_cache()


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("SHARED_AI_DATABASE_URL", TEST_DSN)
    return Settings(_env_file=None, brain_frontier_model="local-env-model")


def test_registry_matches_pop_admin() -> None:
    expected_keys = tuple(EXPECTED_CATEGORIES)
    assert seats.OPS_V4_STAGES == OPS_V4_SEAT_KEYS == expected_keys
    assert tuple(key for key in seats.STAGES if key.startswith("ops_")) == expected_keys
    assert seats.OPTIONAL_STAGES.intersection(expected_keys) == {"ops_rerank"}


@pytest.mark.parametrize("stage", OPS_V4_SEAT_KEYS)
def test_pop_admin_seats_reject_local_writes(stage: str) -> None:
    with pytest.raises(HTTPException) as exc:
        put_model(stage, SeatBody(model="test/model"), Mock())
    assert exc.value.status_code == 404

    conn = Mock()
    with pytest.raises(ValueError, match="unknown model stage"):
        seats.set_seat(stage, "test/model", None, conn)
    conn.execute.assert_not_called()


def test_all_seats_resolve_pop_admin_assignments(
    settings: Settings, monkeypatch: pytest.MonkeyPatch,
) -> None:
    assignments = [
        {
            "feature_key": key,
            "primary_model": f" fixture-provider/primary-{key} ",
            "fallback_model": f" fixture-provider/backup-{key} ",
        }
        for key in EXPECTED_CATEGORIES
    ]
    read = Mock(return_value={"assignments": assignments, "provider_rules": [], "model_routes": []})
    monkeypatch.setattr(seats, "read_runtime_config", read)
    legacy_lookup = Mock(side_effect=AssertionError("unexpected legacy lookup"))
    monkeypatch.setattr(seats, "_db_seats", legacy_lookup)
    resolver = partial(seats.ops_seat_assignment, settings)

    resolved = resolve_all_ops_seats(resolver)
    report = seats.seat_report(settings)
    assert tuple(resolved) == tuple(EXPECTED_CATEGORIES)
    for key, category in EXPECTED_CATEGORIES.items():
        primary = f"fixture-provider/primary-{key}"
        fallback = f"fixture-provider/backup-{key}"
        spec = resolved[key]
        assert isinstance(spec, OpsSeatSpec)
        assert (spec.seat_key, spec.category, spec.primary_model, spec.fallback_model) == (
            key, category, primary, fallback,
        )
        assert seats.ops_seat(settings, key) == (primary, fallback)
        assert seats.stage_model(settings, key) == primary
        assert seats.stage_fallback_model(settings, key, primary_model=primary) == fallback
        assert report[key] == {"model": primary, "source": "page", "env_model": None}
    read.assert_called_once_with(TEST_DSN)
    legacy_lookup.assert_not_called()

    # An authoritative empty snapshot removes previously configured assignments.
    assignments.clear()
    monkeypatch.setattr(seats, "_shared_next_attempt_at", 0.0)
    assert all(resolver(key) == (None, None) for key in EXPECTED_CATEGORIES)
    assert read.call_count == 2


@pytest.mark.parametrize("shared_backend", ["empty", "unavailable", "disabled"])
def test_unconfigured_seats_fail_closed(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
    shared_backend: str,
) -> None:
    read = Mock(return_value={"assignments": [], "provider_rules": [], "model_routes": []})
    if shared_backend == "unavailable":
        read.side_effect = OSError("fixture backend unavailable")
    if shared_backend == "disabled":
        settings = settings.model_copy(update={
            "shared_ai_database_url": None,
            "supabase_url": "https://fixture.invalid",
            "supabase_service_role_key": "fixture-key",
        })
    monkeypatch.setattr(seats, "read_runtime_config", read)
    rest_lookup = Mock(side_effect=AssertionError("unexpected REST lookup"))
    monkeypatch.setattr(seats, "_fetch_shared_ai_payload", rest_lookup)
    legacy_lookup = Mock(side_effect=AssertionError("unexpected legacy lookup"))
    monkeypatch.setattr(seats, "_db_seats", legacy_lookup)
    for key, spec in resolve_all_ops_seats(partial(seats.ops_seat_assignment, settings)).items():
        assert (spec.primary_model, spec.fallback_model) == (None, None)
        assert seats.stage_model(settings, key) is None
        # A primary with a legacy runner-up must still have no v4 fallback.
        assert seats.stage_fallback_model(settings, key, primary_model="gpt-6-luna") is None
    required = set(EXPECTED_CATEGORIES) - {"ops_rerank"}
    assert {r.args[0] for r in caplog.records if r.levelname == "ERROR"} == required
    rest_lookup.assert_not_called()
    legacy_lookup.assert_not_called()
    assert read.call_count == (0 if shared_backend == "disabled" else 1)


def test_unknown_key_does_not_call_resolver(settings: Settings) -> None:
    resolver = Mock()
    with pytest.raises(ValueError, match="unknown Oracle v4 seat 'ops_unknown'"):
        resolve_ops_seat("ops_unknown", resolver)
    resolver.assert_not_called()
    with pytest.raises(ValueError, match="unknown Oracle v4 seat 'answer'"):
        seats.ops_seat_assignment(settings, "answer")


def test_ops_contains_no_hardcoded_models() -> None:
    assert_zero_hardcoded_models()


@pytest.mark.parametrize(
    "model_id",
    [
        "anthropic-direct/claude-haiku-5-5", "gpt-6-luna", "deepseek-v4.1-flash-1214",
        "muse-ember-1.1", "voyage-4-lite", "liquid/d1.3-ultra", "gemini-decision-2",
        "subq-direct/subq-snap-1.3",
    ],
)
def test_model_scan_detects_vendor_ids_in_nested_python_files(tmp_path: Path, model_id: str) -> None:
    module = tmp_path / "nested" / "fixture.py"
    module.parent.mkdir()
    module.write_text(f"model = {model_id!r}\n", encoding="utf-8")
    with pytest.raises(AssertionError, match=r"nested[\\/]fixture\.py:1") as exc:
        assert_zero_hardcoded_models(tmp_path)

    assert str(exc.value).endswith(model_id.rsplit("/", 1)[-1])
