"""Adapt the current POP Admin seats to verified sentence selection."""

import json
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

import httpx

from brain.ai_cost import reply_cost
from brain.config import get_settings
from brain.embed import embed_texts
from brain.llm import message_content, parse_json_reply, post_chat_with_rescue
from brain.seats import screen_only, seat_model
from ops.answer.rerank import Purpose, Selection, Selector
from ops.answer.router import Seat
from ops.answer.verify import Verified

_PROMPT = (Path(__file__).parents[1] / "prompts/ops_answer.md").read_text(encoding="utf-8")


def configured_seat() -> Seat | None:
    settings = get_settings()
    if not screen_only(settings):
        return None
    model = seat_model(settings, "answer")
    embedding = seat_model(settings, "embed")
    if not model and not embedding:
        return None

    def embed(question: str) -> Sequence[float] | None:
        try:
            return embed_texts([question], settings)[0]
        except httpx.TimeoutException as exc:
            raise TimeoutError from exc
        except (RuntimeError, httpx.HTTPError):
            return None  # Retain lexical retrieval when embeddings are unavailable.

    def selector(instruction: str) -> Selector:
        def choose(question: str, purpose: Purpose, candidates: Sequence[Verified]) -> Selection:
            if not candidates or not model:
                return Selection([])
            data = {"question": question, "shape": purpose.shape, "roles": purpose.roles,
                    "candidates": [row.sentence.model_dump(mode="json") for row in candidates]}
            cost = Decimal(0)
            try:
                body = post_chat_with_rescue(
                    {"model": model, "messages": [
                        {"role": "system", "content": _PROMPT + "\n" + instruction
                         + ' Return only JSON {"indices": [0, ...]} with up to 12 zero-based indexes.'},
                        {"role": "user", "content": json.dumps(data, ensure_ascii=False)},
                    ], "max_tokens": 512},
                    settings=settings, timeout=8, error_cls=RuntimeError, label="ops_answer", stage="answer",
                )
                cost = Decimal(str(reply_cost(body, model) or 0))
                result = parse_json_reply(message_content(body))
                indices = result.get("indices") if isinstance(result, dict) else None
                if not isinstance(indices, list) or any(
                    type(i) is not int or not 0 <= i < len(candidates) for i in indices
                ):
                    raise ValueError("invalid answer selection")
            except httpx.TimeoutException as exc:
                raise TimeoutError from exc
            except (RuntimeError, ValueError, httpx.HTTPError):
                # Preserve the verified retrieval order on malformed or unavailable replies.
                return Selection(range(len(candidates)), cost)
            return Selection(indices, cost)

        return choose

    return Seat("answer" if model else "embed", embed if embedding else None,
                selector("Rank relevant evidence for this role.") if model else None,
                selector("Select only sentences that answer the question, in answer order.") if model else None)
