"""The operational package cannot pull in GraphRAG code or tables."""

import ast
import os
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from ops.db import connect
from ops.migrate import SQL_DIR, migrate

FORBIDDEN = {
    "extract",
    "resolve",
    "graph",
    "contradictions",
    "process_pass",
    "flow_understanding",
    "consultant",
    "recommend",
}


@pytest.fixture(scope="session")
def ops_dsn() -> str:
    dsn = os.getenv("BRAIN_TEST_DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
    if not dsn:
        pytest.skip("no test PostgreSQL DSN configured")
    migrate(dsn)
    return dsn


@pytest.fixture
def ops_db(ops_dsn: str) -> Iterator[psycopg.Connection]:
    with connect(ops_dsn) as conn, conn.transaction(force_rollback=True):
        yield conn


def imported_modules(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
        return [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
    return []


def test_ops_legacy_import_wall() -> None:
    root = SQL_DIR.parent
    violations = []
    for path in root.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            for name in imported_modules(node):
                parts = name.split(".")
                if len(parts) > 1 and parts[0] == "brain" and parts[1] in FORBIDDEN:
                    violations.append((path.name, getattr(node, "lineno", 0), name))
    assert not violations


def test_ops_role_cannot_select_legacy_graph(ops_db: Any) -> None:
    ops_db.execute("CREATE SCHEMA IF NOT EXISTS cmap")
    ops_db.execute("CREATE TABLE IF NOT EXISTS cmap.entity (id bigint)")
    ops_db.execute("GRANT USAGE ON SCHEMA cmap TO oracle_ops")
    ops_db.execute("GRANT SELECT ON cmap.entity TO PUBLIC, oracle_ops")
    ops_db.execute(
        (SQL_DIR / "001_ops_roles_and_adapter.sql").read_text(encoding="utf-8")
    )
    with pytest.raises(psycopg.errors.InsufficientPrivilege), ops_db.transaction():
        ops_db.execute("SET LOCAL ROLE oracle_ops")
        ops_db.execute("SELECT * FROM cmap.entity")


def test_ops_sql_replays(ops_dsn: str, ops_db: Any) -> None:
    migrate(ops_dsn, replay_all=True)
    expected = len(list(SQL_DIR.glob("*.sql")))
    assert ops_db.execute("SELECT count(*) FROM ops.schema_file").fetchone() == (expected,)


def test_ops_dsn_ignores_application_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BRAIN_TEST_DATABASE_URL", raising=False)
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://app.invalid/main")
    monkeypatch.setitem(globals(), "migrate", lambda _: pytest.fail("unexpected migration"))
    with pytest.raises(pytest.skip.Exception):
        ops_dsn.__wrapped__()
