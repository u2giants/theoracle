"""Oracle v4 seat catalog and adapter for an injected POP Admin resolver."""

import ast
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

_DECISION_FIRST = (
    "ops_triage",
    "ops_attachment_gate",
    "ops_private_papers",
    "ops_meeting_fluff",
    "ops_question_route",
)
_HEAD_TO_HEAD = (
    "ops_extract",
    "ops_blind_verify",
    "ops_private_cut",
    "ops_credential_screen",
    "ops_rerank",
    "ops_answer",
    "ops_eval_grade",
)
_SPECIALIZED = ("ops_vision_standard", "ops_vision_diagram", "ops_embed")
OPS_V4_SEAT_KEYS = (*_DECISION_FIRST, *_HEAD_TO_HEAD, *_SPECIALIZED)

SeatCategory = Literal["decision_first", "head_to_head", "specialized"]
SeatResolver = Callable[[str], tuple[str | None, str | None]]
_CATEGORIES: dict[str, SeatCategory] = {
    **dict.fromkeys(_DECISION_FIRST, "decision_first"),
    **dict.fromkeys(_HEAD_TO_HEAD, "head_to_head"),
    **dict.fromkeys(_SPECIALIZED, "specialized"),
}


@dataclass(frozen=True)
class OpsSeatSpec:
    seat_key: str
    category: SeatCategory
    primary_model: str | None
    fallback_model: str | None


def resolve_ops_seat(seat_key: str, resolver: SeatResolver) -> OpsSeatSpec:
    """Resolve one registered seat, preserving unset POP Admin assignments."""
    category = _CATEGORIES.get(seat_key)
    if category is None:
        raise ValueError(f"unknown Oracle v4 seat {seat_key!r}")
    primary, fallback = resolver(seat_key)
    return OpsSeatSpec(seat_key, category, primary, fallback)


def resolve_all_ops_seats(resolver: SeatResolver) -> dict[str, OpsSeatSpec]:
    """Resolve the registered seats in catalog order, keyed by seat name."""
    return {key: resolve_ops_seat(key, resolver) for key in OPS_V4_SEAT_KEYS}


_MODEL_ID = re.compile(
    r"(?<![\w-])(?:"
    r"(?:claude|gpt|deepseek|muse|voyage|gemini|gemma|subq|drex|glm|"
    r"qwen|mimo|mistral|pplx|text-embedding|embed)-(?!direct(?:/|$))\w[\w.-]*"
    r"|d1\.3-ultra)(?![\w-])",
    re.IGNORECASE,
)


def assert_zero_hardcoded_models(root: Path | None = None) -> None:
    """Check Python string literals across ops for known vendor model IDs."""
    if root is None:
        root = Path(__file__).resolve().parent
    violations = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if match := _MODEL_ID.search(node.value):
                    violations.append(f"{path.relative_to(root)}:{node.lineno}: {match[0]}")
    if violations:
        raise AssertionError("Hardcoded model IDs in ops:\n" + "\n".join(violations))
