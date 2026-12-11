"""Grade seat ``codex-cli/<model>`` runs on the Codex CLI, else the OpenAI API."""
from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

from brain.eval import run


def _fake_run(returncode: int, reply: str | None):
    calls = []

    def fake(cmd, **kwargs):
        calls.append((cmd, kwargs))
        if reply is not None:
            out = Path(cmd[cmd.index("-o") + 1])
            out.write_text(reply, encoding="utf-8")
        return SimpleNamespace(returncode=returncode, stdout="", stderr="boom")

    return fake, calls


def test_codex_seat_uses_cli(monkeypatch):
    fake, calls = _fake_run(0, '{"declines": true}')
    monkeypatch.setattr(run, "stage_model", lambda s, st: "codex-cli/gpt-6-luna")
    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(
        run, "post_chat_with_rescue", lambda *a, **k: (_ for _ in ()).throw(AssertionError)
    )
    body = run._post_chat([{"role": "user", "content": "q"}], settings=object())
    assert run._content(body) == '{"declines": true}'
    cmd, kwargs = calls[0]
    assert cmd[cmd.index("-m") + 1] == "gpt-6-luna"
    assert "q" in kwargs["input"]


def test_codex_failure_falls_back_to_api(monkeypatch):
    fake, _ = _fake_run(1, None)
    seen = {}
    monkeypatch.setattr(run, "stage_model", lambda s, st: "codex-cli/gpt-6-luna")
    monkeypatch.setattr(subprocess, "run", fake)

    def api(payload, **kwargs):
        seen["model"] = payload["model"]
        return {"choices": [{"message": {"content": "{}"}}]}

    monkeypatch.setattr(run, "post_chat_with_rescue", api)
    run._post_chat([{"role": "user", "content": "q"}], settings=object())
    assert seen["model"] == "openai/gpt-6-luna"


def test_api_seat_unchanged(monkeypatch):
    seen = {}
    monkeypatch.setattr(run, "stage_model", lambda s, st: "openai/gpt-6-luna")
    monkeypatch.setattr(
        run, "post_chat_with_rescue",
        lambda payload, **k: seen.setdefault("m", payload["model"]) and {},
    )
    run._post_chat([{"role": "user", "content": "q"}], settings=object())
    assert seen["m"] == "openai/gpt-6-luna"
