"""Fixes for the 2026-12-02 failed email/Teams reads (#768)."""

from __future__ import annotations

import json

import httpx
import pytest

import brain.embed as embed_mod
from brain.config import Settings
from brain.read.transcript import TranscriptError, parse_turns


def test_empty_json_turn_is_skipped_not_fatal() -> None:
    raw = json.dumps(
        [
            {"speaker": "A", "text": "hello"},
            {"speaker": "B", "text": ""},
            {"text": ""},
            {"text": "   "},
            {"speaker": "A", "text": "bye"},
        ]
    )
    turns = parse_turns(raw)
    assert [t.text for t in turns] == ["hello", "bye"]


def test_all_empty_turns_still_fail() -> None:
    with pytest.raises(TranscriptError, match="all 1 transcript JSON turns contained no text"):
        parse_turns(json.dumps([{"speaker": "A", "text": ""}]))


def test_nonempty_turn_requires_a_speaker() -> None:
    with pytest.raises(TranscriptError, match="no speaker"):
        parse_turns(json.dumps([{"text": "hello"}]))


def test_embed_survives_four_provider_failures(monkeypatch) -> None:
    monkeypatch.setattr(embed_mod, "EMBED_BACKOFF_SECONDS", 0)
    calls = {"n": 0}

    def post(*_a, **_k):
        calls["n"] += 1
        if calls["n"] < 5:
            return httpx.Response(502, text="bad gateway")
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [0.1]}]})

    monkeypatch.setattr(embed_mod.httpx, "post", post)
    monkeypatch.setattr(embed_mod, "stage_model", lambda s, stage: "m/embed")
    monkeypatch.setattr(embed_mod, "apply_to_payload", lambda payload, scopes: payload)
    monkeypatch.setattr(embed_mod, "log_openrouter_call", lambda **kwargs: None)

    vectors, _ = embed_mod._post_embeddings(["a"], Settings(openrouter_api_key="test"))
    assert vectors == [[0.1]]
    assert calls["n"] == 5
