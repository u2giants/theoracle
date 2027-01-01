"""Exercise both service roles without binding a socket or starting real jobs."""

from unittest.mock import MagicMock

import pytest

from brain import __main__ as entry
from brain.config import Settings


@pytest.mark.parametrize("mode", ["api", "worker", "all"])
def test_run_modes(mode: str, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = Settings.model_validate({"brain_run_mode": mode})
    monkeypatch.setattr(entry, "get_settings", lambda: settings)
    monkeypatch.setattr(entry.kept_log, "start", MagicMock())
    ready_marker = MagicMock()
    monkeypatch.setattr(entry, "WORKER_READY", ready_marker)
    migrate = MagicMock()
    cancel_reads = MagicMock()
    serve = MagicMock()
    real_event = entry.threading.Event()
    stop = MagicMock(wraps=real_event)
    signals: dict[int, object] = {}

    def signal_while_waiting() -> None:
        ready_marker.touch.assert_called_once()
        handler = signals[entry.signal.SIGTERM]
        assert callable(handler)
        handler(entry.signal.SIGTERM, None)

    stop.wait.side_effect = signal_while_waiting
    threads: list[str] = []
    from brain import main as api

    flush = MagicMock()
    monkeypatch.setattr(api, "flush_runtime_observations", flush)
    monkeypatch.setattr(entry, "migrate", migrate)
    monkeypatch.setattr(entry, "end_job_reads", cancel_reads)
    monkeypatch.setattr(entry, "wait_for_boot_time", lambda _stop: None)
    monkeypatch.setattr(entry, "_serve", serve)
    monkeypatch.setattr(entry.signal, "signal", signals.__setitem__)
    monkeypatch.setattr(entry.threading, "Event", lambda: stop)

    def thread(*, name: str, **_kwargs: object) -> MagicMock:
        return MagicMock(start=MagicMock(side_effect=lambda: threads.append(name)))

    monkeypatch.setattr(entry.threading, "Thread", thread)
    entry.main()

    assert migrate.call_count == (mode != "api")
    assert serve.call_count == (mode != "worker")
    assert ("after-start-up" in threads) == (mode != "api")
    assert any(name.startswith("brain-worker-") for name in threads) == (mode != "api")
    assert "brain-entity-vector" not in threads
    assert ("start-warm-up" in threads) == (mode != "worker")
    assert stop.wait.call_count == (mode == "worker")
    assert cancel_reads.call_count == flush.call_count == (mode == "worker")
    assert ready_marker.touch.call_count == (mode == "worker")
    assert ready_marker.unlink.call_count == (2 if mode == "worker" else 0)
    assert stop.is_set()
    assert set(signals) == ({entry.signal.SIGTERM, entry.signal.SIGINT} if mode == "worker" else set())
    if mode == "api":
        assert threads == ["start-warm-up"]


def test_default_run_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BRAIN_RUN_MODE", raising=False)
    assert Settings().brain_run_mode == "all"
