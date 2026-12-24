"""Restart coverage for the relations flex cache."""

import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from brain import db
from brain import llm_batch as lb


def test_restart_mid_round_two(monkeypatch: pytest.MonkeyPatch) -> None:
    rows: dict[str, Any] = {}
    pool = MagicMock()
    conn = pool.connection.return_value.__enter__.return_value

    def execute(sql: str, params: tuple[Any, ...]) -> Any:
        if sql.startswith("INSERT"):
            # Simulate jsonb reordering object keys during storage.
            rows[params[0]] = json.loads(json.dumps(params[1].obj, sort_keys=True))
        elif sql.startswith("SELECT"):
            return MagicMock(
                fetchall=lambda: [(k, rows[k]) for k in params[0] if k in rows]
            )

    monkeypatch.setattr(db, "get_pool", lambda: pool)
    conn.execute.side_effect = execute
    posts = []
    usage = {"input_tokens": 25, "output_tokens": 10, "cached_tokens": 5}

    def post(model: str, item: lb.BatchItem, **kwargs: Any) -> lb.BatchResult:
        posts.append(item.custom_id)
        return lb.BatchResult(
            item.custom_id, "ok", {"facts": [{"z": 1, "a": 2}]}, usage
        )

    monkeypatch.setattr(lb, "_post_flex_response", post)
    settings = lb.Settings(brain_openai_api_key="sk-test")

    def run(items: list[lb.BatchItem]) -> dict[str, lb.BatchResult]:
        return lb.run_flex(
            "openai/gpt-5.2", items, settings=settings, parse=json.loads, cache=True
        )

    def round_two() -> list[lb.BatchItem]:
        first = run([lb.BatchItem("first", "extract json")])["first"]
        assert first.usage == usage
        return [
            lb.BatchItem(cid, "audit " + json.dumps(first.payload))
            for cid in ("a", "b")
        ]

    run(round_two()[:1])
    resumed = run(round_two())
    assert posts == ["first", "a", "b"]
    assert resumed["a"].usage == resumed["b"].usage == usage
