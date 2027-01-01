"""Bounded retrieval and synthesis hooks supplied by the calling model seat."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from ops.answer.verify import Verified


@dataclass(frozen=True)
class Purpose:
    shape: str
    roles: tuple[tuple[str, str | None], ...]
    node_ids: tuple[int, ...]


@dataclass(frozen=True)
class Selection:
    indices: Sequence[int]
    cost_usd: Decimal = Decimal(0)


type Selector = Callable[[str, Purpose, Sequence[Verified]], Selection]
type Embedder = Callable[[str], Sequence[float] | None]


def select(
    hook: Selector | None, question: str, purpose: Purpose,
    candidates: Sequence[Verified], limit: int,
) -> tuple[list[Verified], Decimal]:
    if hook is None:
        return list(candidates[:limit]), Decimal(0)
    inputs = tuple(Verified(row.sentence.model_copy(deep=True), row.evidence_ids) for row in candidates)
    result = hook(question, purpose, inputs)
    if not result.cost_usd.is_finite() or result.cost_usd < 0:
        raise ValueError("invalid seat cost")
    indices = dict.fromkeys(result.indices)
    if any(type(i) is not int or not 0 <= i < len(candidates) for i in indices):
        raise ValueError("selection must point to supplied evidence")
    return [candidates[i] for i in list(indices)[:limit]], result.cost_usd
