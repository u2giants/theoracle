import json

import pytest

from brain.config import Settings
from brain.llm import OPENROUTER_BASE_URL, resolve_provider, strip_provider_prefix
from brain.read import vision

WORKFLOW_MODEL = "openrouter/anthropic/claude-haiku-5.5"


def reply(diagram):
    content = {"page_text": "Original text", "diagram": diagram}
    return {
        "choices": [{"message": {"content": json.dumps(content)}}],
        "usage": {"total_tokens": 20},
    }


@pytest.mark.parametrize("kind", ["flowchart", "org_chart", None])
def test_workflow_route_only_reads_detected_flowcharts(monkeypatch, kind):
    base = {"kind": kind, "edges": []} if kind else None
    edge = {"from": "start", "to": "end"}
    enhanced = {"kind": "flowchart", "edges": [edge]}
    calls = []
    monkeypatch.setattr(vision, "_post_chat", lambda *_: reply(base))

    def specialized(payload, settings):
        calls.append(payload)
        return reply(enhanced)

    monkeypatch.setattr(vision, "_send_vision", specialized)
    usage = {}
    visual = vision.visual_read(
        b"image", settings=Settings(brain_workflow_vision_model=WORKFLOW_MODEL), usage=usage
    )
    assert visual["page_text"] == "Original text"
    if kind == "flowchart":
        assert visual["diagram"] == enhanced
        assert calls[0]["model"] == WORKFLOW_MODEL
        assert calls[0]["reasoning"]["effort"] == "medium"
        assert usage == {"vision_calls": 2, "vision_tokens": 40}
    else:
        assert visual["diagram"] == base
        assert calls == []
        assert usage == {"vision_calls": 1, "vision_tokens": 20}


def test_missing_workflow_arrows_preserves_general_read_with_warning(monkeypatch):
    base = {"kind": "flowchart", "edges": [{"from": "a", "to": "b"}]}
    monkeypatch.setattr(vision, "_post_chat", lambda *_: reply(base))
    monkeypatch.setattr(vision, "_send_vision", lambda *_: reply({"kind": "flowchart", "edges": []}))
    notes = vision.start_read_notes()
    try:
        visual = vision.visual_read(
            b"image", settings=Settings(brain_workflow_vision_model=WORKFLOW_MODEL)
        )
        assert visual["diagram"] == base
        assert len(notes) == 1
    finally:
        vision._UNREADABLE.set(None)


def test_explicit_workflow_route_uses_gateway_even_if_direct_key_exists():
    settings = Settings(anthropic_api_key="direct", openrouter_api_key="gateway")
    assert resolve_provider(WORKFLOW_MODEL, settings) == (OPENROUTER_BASE_URL, "gateway")
    assert strip_provider_prefix(WORKFLOW_MODEL, OPENROUTER_BASE_URL) == "anthropic/claude-haiku-5.5"
