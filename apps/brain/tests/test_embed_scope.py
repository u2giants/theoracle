"""#768: chat-probe 'text' rules must not govern embeddings calls."""

from types import SimpleNamespace

import httpx
import pytest

from brain import embed, provider_registry
from brain.config import Settings

BLOCK = {
    "model_id": "voyageai/voyage-4-lite",
    "provider_slug": "voyageai",
    "task_scope": "text",
    "status": "block",
}


def _payload(monkeypatch, rules):
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: rules)
    monkeypatch.setattr(provider_registry, "get_settings", lambda: SimpleNamespace())
    monkeypatch.setattr(provider_registry, "endpoint_tags", lambda _m: [])
    monkeypatch.setattr(provider_registry, "zero_retention_models", frozenset)
    return embed._embeddings_payload(
        ["x"], SimpleNamespace(brain_embed_dims=1024), "voyageai/voyage-4-lite"
    )


def test_chat_text_block_does_not_ignore_embedding_provider(monkeypatch):
    payload = _payload(monkeypatch, [BLOCK])
    assert "voyageai" not in (payload.get("provider") or {}).get("ignore", [])


def test_embedding_scoped_block_still_applies(monkeypatch):
    payload = _payload(monkeypatch, [{**BLOCK, "task_scope": "embedding"}])
    assert "voyageai" in payload["provider"]["ignore"]


def test_outcomes_are_reported_under_the_embedding_scope(monkeypatch):
    seen = []
    monkeypatch.setattr(embed, "stage_model", lambda _s, _stage: "voyageai/voyage-4-lite")
    monkeypatch.setattr(embed, "log_openrouter_call", lambda **kw: seen.append(kw["task_scopes"]))
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: [])
    monkeypatch.setattr(provider_registry, "zero_retention_models", frozenset)
    good = {"data": [{"index": 0, "embedding": [0.1]}]}
    replies = iter([httpx.Response(200, json=good), httpx.Response(503, text="busy")])
    monkeypatch.setattr(embed.httpx, "post", lambda *a, **k: next(replies))
    settings = Settings(_env_file=None, openrouter_api_key="k")
    embed._post_embeddings_once(["x"], settings)
    with pytest.raises(embed.EmbedError):
        embed._post_embeddings_once(["x"], settings)
    assert seen == [("embedding",), ("embedding",)]
