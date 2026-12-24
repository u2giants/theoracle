"""#768: chat-probe 'text' rules must not govern embeddings calls."""

from types import SimpleNamespace

from brain import embed, provider_registry

BLOCK = {
    "model_id": "voyageai/voyage-4-lite",
    "provider_slug": "voyageai",
    "task_scope": "text",
    "status": "block",
}


def _payload(monkeypatch, rules):
    monkeypatch.setattr(provider_registry, "shared_provider_rules", lambda _s: rules)
    monkeypatch.setattr(provider_registry, "get_settings", lambda: SimpleNamespace())
    return embed._embeddings_payload(
        ["x"], SimpleNamespace(brain_embed_dims=1024), "voyageai/voyage-4-lite"
    )


def test_chat_text_block_does_not_ignore_embedding_provider(monkeypatch):
    payload = _payload(monkeypatch, [BLOCK])
    assert "voyageai" not in (payload.get("provider") or {}).get("ignore", [])


def test_embedding_scoped_block_still_applies(monkeypatch):
    payload = _payload(monkeypatch, [{**BLOCK, "task_scope": "embedding"}])
    assert "voyageai" in payload["provider"]["ignore"]
