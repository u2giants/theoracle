"""Vision-model transcription of pages and diagrams (plan step 3).

The image is DATA, never instructions; the prompt lives in
``brain/prompts/read_visual.md`` and is loaded at runtime. Model ids come from
the environment only (plan §8) and never appear in this code.
"""

from __future__ import annotations

import base64
import io
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageOps

from brain.config import Settings, get_settings
from brain.llm import (
    ANTHROPIC_BASE_URL,
    OPENROUTER_BASE_URL,
    is_non_retryable_exception,
    mark_non_retryable,
    parse_json_reply,
    resolve_provider,
)
from brain.read.attachment_batch import active_batch
from brain.read.picture_secrets import PictureScreenError, check_picture
from brain.seats import stage_model
from brain.stage_chat import stage_chat

PROMPT_PATH = Path(__file__).resolve().parents[1] / "prompts" / "read_visual.md"


MAX_NOTE_CHARS = 500
# A full page takes about 5,000. With no limit set, the half-price batch cuts every
# answer at 1,024, which leaves broken JSON and fails the file (#2047).
MAX_ANSWER_TOKENS = 16384
# The reader refuses a larger picture, and the whole file fails (#2047).
MAX_SENT_PIXELS = 8000  # on one side
MAX_SENT_BYTES = 10 * 1024 * 1024  # after base64
logger = logging.getLogger(__name__)

_UNREADABLE: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "read_unreadable_regions", default=None
)


class VisionError(RuntimeError):
    """Raised when the vision model cannot transcribe a page."""


class VisionScreenError(VisionError):
    """Raised when the local picture security check cannot complete."""


@contextmanager
def collect_read_notes() -> Iterator[list[dict[str, Any]]]:
    """Collect unreadable-region notes for the duration of one read."""
    notes: list[dict[str, Any]] = []
    token = _UNREADABLE.set(notes)
    try:
        yield notes
    finally:
        _UNREADABLE.reset(token)


def note_unreadable(locator: dict[str, Any] | None, note: str) -> None:
    """Record one part of a source that could not be read, if collecting."""
    notes = _UNREADABLE.get()
    text = note.strip()
    if notes is None or not text:
        return
    notes.append({"locator": dict(locator or {}), "note": text[:MAX_NOTE_CHARS]})


def unreadable_notes(value: Any) -> list[str]:
    """Normalise the model's ``unreadable_regions`` into a list of notes.

    The prompt asks for a short string; models also return a list of strings
    or of objects, so all three shapes are accepted.
    """
    if isinstance(value, str):
        items: list[Any] = [value]
    elif isinstance(value, list):
        items = value
    elif isinstance(value, dict):
        items = [value]
    else:
        return []
    out: list[str] = []
    for item in items:
        if isinstance(item, dict):
            text = item.get("note") or item.get("description") or item.get("text")
            if not isinstance(text, str):
                text = json.dumps(item, ensure_ascii=False, sort_keys=True)
        else:
            text = str(item) if item is not None else ""
        text = text.strip()
        if text:
            out.append(text)
    return out


def load_visual_prompt() -> str:
    """Return the runtime prompt text for visual transcription."""
    return PROMPT_PATH.read_text(encoding="utf-8")


def _post_chat(
    messages: list[dict[str, Any]], settings: Settings, *, model: str | None = None
) -> dict[str, Any]:
    """POST one chat-completions request and return the response body."""
    model = model or stage_model(settings, "vision")
    if model is None:
        raise VisionError("BRAIN_VISION_MODEL is not set")
    return _send_vision(
        {
            "model": model,
            "messages": messages,
            "temperature": 0,
            "max_tokens": MAX_ANSWER_TOKENS,
        },
        settings,
    )


def _send_vision(
    payload: dict[str, Any], settings: Settings, *, stage: str = "vision"
) -> dict[str, Any]:
    rest = dict(payload)
    model = rest.pop("model", None)
    messages = rest.pop("messages")
    temperature = rest.pop("temperature", None)
    max_tokens = rest.pop("max_tokens", None)
    return stage_chat(
        stage,
        messages,
        settings,
        model=model,
        temperature=temperature,
        max_tokens=max_tokens,
        extra=rest,
        timeout=120.0,
        error_cls=VisionError,
        label="vision",
        task_scopes=("vision_tagging", "structured_vision_tagging"),
    )


def parse_visual_json(content: str) -> dict[str, Any]:
    """Parse the model's JSON object, tolerating a surrounding code fence."""
    try:
        value = parse_json_reply(content)
    except ValueError as exc:
        raise VisionError("vision response is not valid JSON") from exc
    if not isinstance(value, dict):
        raise VisionError("vision response is not a JSON object")
    return value


def flatten_alpha(image_bytes: bytes, media_type: str) -> tuple[bytes, str]:
    """Composite any transparency onto white and return PNG bytes.

    An animated picture becomes its first frame, the only one that is checked
    for credentials (#2112).
    Several vision models read a transparent background as black, so a
    black-on-transparent diagram arrives as an all-black image (#418).
    Still images without an alpha channel are returned unchanged.
    """
    try:
        with Image.open(io.BytesIO(image_bytes)) as image:
            has_alpha = image.mode in ("RGBA", "LA") or (
                image.mode == "P" and "transparency" in image.info
            )
            if not has_alpha and getattr(image, "n_frames", 1) == 1:
                return image_bytes, media_type
            rgba = image.convert("RGBA")
    except (OSError, ValueError):
        return image_bytes, media_type
    background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
    background.alpha_composite(rgba)
    out = io.BytesIO()
    background.convert("RGB").save(out, format="PNG")
    return out.getvalue(), "image/png"


def fit_limits(image_bytes: bytes, media_type: str) -> tuple[bytes, str]:
    """Shrink a picture the reader would refuse; any other stays as it is."""

    def fits(size: tuple[int, int], data: bytes) -> bool:
        return max(size) <= MAX_SENT_PIXELS and (len(data) + 2) // 3 * 4 <= MAX_SENT_BYTES

    try:
        with Image.open(io.BytesIO(image_bytes)) as image:
            if fits(image.size, image_bytes):
                return image_bytes, media_type
            picture = ImageOps.exif_transpose(image).convert("RGB")
    except (OSError, ValueError):
        return image_bytes, media_type
    side = min(max(picture.size), MAX_SENT_PIXELS)
    while True:
        picture.thumbnail((side, side), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        picture.save(out, format="JPEG", quality=92, subsampling=0)
        if fits(picture.size, out.getvalue()):
            return out.getvalue(), "image/jpeg"
        side = side * 3 // 4


def visual_read(
    image_bytes: bytes,
    media_type: str = "image/png",
    settings: Settings | None = None,
    usage: dict[str, int] | None = None,
    locator: dict[str, Any] | None = None,
    *,
    optional: bool = False,
) -> dict[str, Any]:
    """Transcribe one page image.

    Returns ``{"page_text", "diagram", "unreadable_regions"}`` exactly as the
    prompt specifies. ``usage`` collects token counts when the caller passes a
    dict (plan §11: log tokens per job). Any ``unreadable_regions`` are
    recorded against ``locator`` for the read job that is collecting notes
    (``collect_read_notes``), so missing content is never silently dropped.
    """
    cfg = settings if settings is not None else get_settings()
    image_bytes, media_type = flatten_alpha(image_bytes, media_type)
    image_bytes, media_type = fit_limits(image_bytes, media_type)
    try:
        check_picture(image_bytes)  # before any provider sees it (#2047)
    except PictureScreenError as exc:
        raise VisionScreenError(str(exc)) from exc
    encoded = base64.b64encode(image_bytes).decode("ascii")
    messages: list[dict[str, Any]] = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": load_visual_prompt()},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{media_type};base64,{encoded}"},
                },
            ],
        }
    ]
    batch = active_batch()
    if batch is not None:
        result = batch.request(
            messages[0]["content"][0]["text"], messages[0]["content"][1]["image_url"]["url"],
            optional=optional,
        )
        if result is not None:
            visual = _decode_batch_visual(result, usage)
        elif batch.collect_only:
            visual = _decode_visual(_post_chat(messages, cfg), usage)
        else:
            return {}
    else:
        visual = _decode_visual(_post_chat(messages, cfg), usage)
    model = (stage_model(cfg, "workflow_vision") or "").strip()
    diagram = visual.get("diagram")
    if model and isinstance(diagram, dict) and str(diagram.get("kind")).casefold() == "flowchart":
        try:
            result = None
            if batch is not None:
                result = batch.request(
                    messages[0]["content"][0]["text"], messages[0]["content"][1]["image_url"]["url"],
                    workflow=True,
                )
            if result is not None:
                workflow = _decode_batch_visual(result, usage)
            elif batch is not None and not batch.collect_only:
                workflow = visual
            else:
                payload: dict[str, Any] = {"model": model, "messages": messages, "max_tokens": MAX_ANSWER_TOKENS}
                base_url, _ = resolve_provider(model, cfg)
                if base_url == ANTHROPIC_BASE_URL:
                    payload["_anthropic_effort"] = "medium"
                elif base_url == OPENROUTER_BASE_URL:
                    payload["reasoning"] = {"effort": "medium", "exclude": True}
                    payload["provider"] = {"require_parameters": True}
                workflow = _decode_visual(_send_vision(payload, cfg, stage="workflow_vision"), usage)
            updated = workflow.get("diagram")
            if not _usable_flowchart(updated):
                raise VisionError("workflow reader did not return flowchart arrows")
            visual["diagram"] = updated
            visual["unreadable_regions"] = (
                unreadable_notes(visual.get("unreadable_regions"))
                + unreadable_notes(workflow.get("unreadable_regions"))
            )
        except (VisionError, httpx.HTTPError) as exc:
            logger.warning("workflow diagram read failed (%s); keeping first pass", type(exc).__name__)
            note_unreadable(locator, "The workflow-specific read failed. The general read was retained.")
    for note in unreadable_notes(visual.get("unreadable_regions")):
        note_unreadable(locator, note)
    return visual


def _usable_flowchart(diagram: Any) -> bool:
    """True when ``render_diagram`` can draw every node and arrow."""
    if not isinstance(diagram, dict) or diagram.get("kind") != "flowchart":
        return False
    edges, nodes = diagram.get("edges"), diagram.get("nodes") or []
    return (
        isinstance(edges, list)
        and bool(edges)
        and all(
            isinstance(e, dict) and all(str(e.get(end) or "").strip() for end in ("from", "to"))
            for e in edges
        )
        and isinstance(nodes, list)
        and all(isinstance(n, dict) and str(n.get("id") or "").strip() for n in nodes)
        and isinstance(diagram.get("swimlanes") or [], list)
    )


def _decode_batch_visual(result: dict[str, Any], usage: dict[str, int] | None) -> dict[str, Any]:
    if result.get("error"):
        err = VisionError(result["error"])
        if is_non_retryable_exception(err):
            mark_non_retryable(err)
        raise err
    if usage is not None:
        usage["vision_calls"] = usage.get("vision_calls", 0) + 1
        usage["vision_tokens"] = usage.get("vision_tokens", 0) + result["usage"].get("total_tokens", 0)
    return dict(result["payload"])


def _decode_visual(body: dict[str, Any], usage: dict[str, int] | None) -> dict[str, Any]:
    try:
        content = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise VisionError("vision response has no message content") from exc
    if not isinstance(content, str):
        raise VisionError("vision message content is not text")
    if usage is not None:
        usage["vision_calls"] = usage.get("vision_calls", 0) + 1
        reported = body.get("usage") or {}
        tokens = reported.get("total_tokens")
        if isinstance(tokens, int):
            usage["vision_tokens"] = usage.get("vision_tokens", 0) + tokens
    return parse_visual_json(content)


def render_diagram(diagram: dict[str, Any]) -> str:
    """Render a diagram JSON as text lines of ``->`` edges.

    Later steps are text-based, so the structure has to be visible in the chunk
    text: one line per edge, node labels quoted, edge labels in brackets.
    """
    kind = str(diagram.get("kind") or "diagram").upper()
    lanes = diagram.get("swimlanes") or []
    if lanes:
        head = f"{kind} (swimlanes: {', '.join(str(lane) for lane in lanes)})."
    else:
        head = f"{kind}."
    labels: dict[str, str] = {}
    for node in diagram.get("nodes") or []:
        labels[str(node.get("id"))] = str(node.get("label") or "")
    lines = [head]
    for edge in diagram.get("edges") or []:
        left = str(edge.get("from") or "")
        right = str(edge.get("to") or "")
        label = str(edge.get("label") or "").strip()
        suffix = f" [{label}]" if label else ""
        left_label = labels.get(left, left)
        right_label = labels.get(right, right)
        lines.append(f'{left} "{left_label}" -> {right} "{right_label}"{suffix}')
    return "\n".join(lines)


def build_visual_text(visual: dict[str, Any], native_text: str = "") -> str:
    """Combine native text, the vision ``page_text`` and any diagram rendering.

    The vision output augments existing page text and replaces it when the page
    had none (plan step 3). Diagram structure is appended as ``->`` lines so
    text-based steps see it.
    """
    page_text = str(visual.get("page_text") or "").strip()
    parts: list[str] = []
    native = native_text.strip()
    if native:
        parts.append(native)
    if page_text:
        parts.append(page_text)
    diagram = visual.get("diagram")
    if isinstance(diagram, dict):
        parts.append(render_diagram(diagram))
    return "\n".join(parts).strip()
