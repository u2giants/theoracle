import base64
import io
import json

import httpx
import pytest
from PIL import Image

from brain import llm
from brain.config import Settings
from brain.read import vision

WORKFLOW_MODEL = "anthropic-direct/claude-opus-5-5"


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

    def specialized(payload, settings, *, stage="vision"):
        assert stage == "workflow_vision"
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
        assert calls[0]["_anthropic_effort"] == "medium"
        assert usage == {"vision_calls": 2, "vision_tokens": 40}
    else:
        assert visual["diagram"] == base
        assert calls == []
        assert usage == {"vision_calls": 1, "vision_tokens": 20}


@pytest.mark.parametrize(
    "bad",
    [
        {"edges": []}, {"edges": ["a -> b"]}, {"edges": [{}]}, {"edges": {"from": "a"}},
        {"edges": [{"from": "a", "to": "b"}], "nodes": ["a"]},
    ],
)
def test_unusable_workflow_read_preserves_general_read_with_warning(monkeypatch, bad):
    base = {"kind": "flowchart", "edges": [{"from": "a", "to": "b"}]}
    monkeypatch.setattr(vision, "_post_chat", lambda *_: reply(base))
    monkeypatch.setattr(vision, "_send_vision", lambda *_, **_kw: reply({"kind": "flowchart", **bad}))
    notes = vision.start_read_notes()
    try:
        visual = vision.visual_read(
            b"image", settings=Settings(brain_workflow_vision_model=WORKFLOW_MODEL)
        )
        assert visual["diagram"] == base
        assert len(notes) == 1
    finally:
        vision._UNREADABLE.set(None)


def test_workflow_openrouter_preserves_medium_effort(monkeypatch):
    base = {"kind": "flowchart", "edges": []}
    enhanced = {"kind": "flowchart", "edges": [{"from": "start", "to": "end"}]}
    monkeypatch.setattr(vision, "_post_chat", lambda *_: reply(base))
    monkeypatch.setattr(llm, "apply_to_payload", lambda payload, _: payload)

    def post(url, *, headers, json, timeout):
        assert url == f"{llm.OPENROUTER_BASE_URL}/chat/completions"
        assert headers["Authorization"] == "Bearer gateway"
        assert json["model"] == "anthropic/claude-opus-5.5"
        assert json["reasoning"] == {"effort": "medium", "exclude": True}
        assert json["provider"] == {"require_parameters": True}
        assert "_anthropic_effort" not in json
        return httpx.Response(200, json=reply(enhanced))

    monkeypatch.setattr(llm.httpx, "post", post)
    settings = Settings(
        brain_workflow_vision_model="openrouter/anthropic/claude-opus-5.5",
        anthropic_api_key="direct",
        openrouter_api_key="gateway",
    )
    assert vision.visual_read(b"image", settings=settings)["diagram"] == enhanced


def test_workflow_native_anthropic_preserves_medium_effort(monkeypatch):
    def post(url, *, headers, json, timeout):
        assert url == "https://api.anthropic.com/v1/messages"
        assert headers["x-api-key"] == "direct"
        assert json["model"] == "claude-opus-5-5"
        assert json["thinking"] == {"type": "adaptive"}
        assert json["output_config"] == {"effort": "medium"}
        assert json["messages"][0]["content"][0]["source"]["type"] == "base64"
        return httpx.Response(
            200,
            json={
                "content": [{"type": "text", "text": "{}"}],
                "usage": {"input_tokens": 11, "output_tokens": 9},
            },
        )

    monkeypatch.setattr(llm, "is_background", lambda: False)
    monkeypatch.setattr(llm.httpx, "post", post)
    out = vision._send_vision(
        {
            "model": WORKFLOW_MODEL,
            "max_tokens": 16384,
            "_anthropic_effort": "medium",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,aW1hZ2U="}}
                    ],
                }
            ],
        },
        Settings(anthropic_api_key="direct", openrouter_api_key="gateway"),
    )
    assert out["usage"]["total_tokens"] == 20
    assert out["choices"][0]["message"]["content"] == "{}"


def test_a_half_price_picture_answer_has_room_for_a_full_page(monkeypatch):
    """The batch cuts an answer at 1,024 tokens unless a limit is sent (#2047)."""
    from brain import anthropic_batch

    sent = []

    def run_one(body, **_):
        sent.append(anthropic_batch._native_request(body)["max_tokens"])
        return {"choices": [{"message": {"content": "{}"}}], "usage": {}}

    monkeypatch.setattr(llm, "is_background", lambda: True)
    monkeypatch.setattr(anthropic_batch, "run_one", run_one)
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,aW1hZ2U="}}
    vision._post_chat(
        [{"role": "user", "content": [image]}],
        Settings(anthropic_api_key="direct"),
        model="anthropic/claude-haiku-5.5",
    )
    assert sent == [16384]


@pytest.mark.parametrize("size", [(9000, 100), (2200, 2200)])
def test_a_picture_over_the_readers_limits_is_sent_smaller(monkeypatch, size):
    """10 MB after base64 and 8,000 pixels a side; the whole file failed (#2047)."""
    noise = Image.effect_noise(size, 90).convert("RGB")
    out = io.BytesIO()
    noise.save(out, format="PNG" if size[0] > 8000 else "BMP")
    sent = []

    def post(messages, settings, **_):
        sent.append(messages[0]["content"][1]["image_url"]["url"])
        return {"choices": [{"message": {"content": "{}"}}]}

    monkeypatch.setattr(vision, "_post_chat", post)
    monkeypatch.setattr(vision, "check_picture", lambda data: None)
    vision.visual_read(out.getvalue(), "image/png", Settings())
    head, data = sent[0].split(",", 1)
    assert head == "data:image/jpeg;base64" and len(data) <= vision.MAX_SENT_BYTES
    with Image.open(io.BytesIO(base64.b64decode(data))) as shown:
        assert max(shown.size) == min(max(size), 8000)


def test_a_picture_within_the_limits_is_not_changed():
    out = io.BytesIO()
    Image.new("RGB", (300, 200), "white").save(out, format="PNG")
    assert vision.fit_limits(out.getvalue(), "image/png") == (out.getvalue(), "image/png")
