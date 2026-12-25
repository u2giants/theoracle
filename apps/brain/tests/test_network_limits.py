"""A connection the network dropped must fail within about a minute (#768)."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import brain
from brain.db import NETWORK_LIMITS, get_pool, page_connections, question_connections


def _reached_libpq(conn: Any) -> bool:
    used = {option.keyword.decode(): option.val for option in conn.pgconn.info}
    return all(used[name] == str(value).encode() for name, value in NETWORK_LIMITS.items())


def test_the_limits_reach_every_pool() -> None:
    with get_pool().connection() as conn:
        assert _reached_libpq(conn)
    for own_pool in (question_connections, page_connections):
        with own_pool(), get_pool().connection() as conn:
            assert _reached_libpq(conn)


def test_every_direct_connection_has_the_limits() -> None:
    root = Path(brain.__file__).parent
    found, without = 0, []
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            owner = node.func.value
            if node.func.attr != "connect" or not isinstance(owner, ast.Name):
                continue
            if owner.id not in ("psycopg", "Connection", "_SharedConnection"):
                continue
            found += 1
            if not any(
                kw.arg is None and isinstance(kw.value, ast.Name) and kw.value.id == "NETWORK_LIMITS"
                for kw in node.keywords
            ):
                without.append(f"{path.relative_to(root)}:{node.lineno}")
    assert found and not without
