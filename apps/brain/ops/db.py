# mypy: disallow_any_generics, disallow_subclassing_any, disallow_untyped_calls
# mypy: disallow_untyped_defs, disallow_incomplete_defs, check_untyped_defs, disallow_untyped_decorators
# mypy: warn_redundant_casts, warn_unused_ignores, warn_return_any, no_implicit_reexport
# mypy: strict_equality, extra_checks, allow_redefinition
"""Connections for Oracle's operational database."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from threading import Lock
from typing import Literal
from uuid import UUID

import psycopg
from psycopg.rows import TupleRow
from psycopg_pool import ConnectionPool


@contextmanager
def connect(
    dsn: str | None = None, *, restricted: bool = False, employee_id: UUID | None = None
) -> Iterator[psycopg.Connection[TupleRow]]:
    """Run as the trusted service, or scope a transaction to an authenticated employee."""
    with psycopg.connect(dsn or os.environ["DATABASE_URL"]) as conn:
        if restricted:
            conn.execute("SET LOCAL ROLE oracle_ops")
            conn.execute(
                "SELECT set_config('ops.employee_id', %s, true)",
                (str(employee_id) if employee_id else "",),
            )
        yield conn


type Lane = Literal["interactive", "worker"]
_pools: dict[Lane, ConnectionPool[psycopg.Connection[TupleRow]]] = {}
_pool_lock = Lock()


def _pool(lane: Lane) -> ConnectionPool[psycopg.Connection[TupleRow]]:
    with _pool_lock:
        if lane not in _pools:
            pool = ConnectionPool(
                os.environ["DATABASE_URL"], name=f"ops-{lane}", min_size=0,
                max_size=4 if lane == "interactive" else 2, max_waiting=16,
                timeout=3, open=False,
            )
            pool.open()
            _pools[lane] = pool
        return _pools[lane]


@contextmanager
def pooled(
    *, restricted: bool = True, employee_id: UUID | None = None, lane: Lane = "interactive",
) -> Iterator[psycopg.Connection[TupleRow]]:
    # A transaction owns both settings. Pool return rolls them back on error.
    with _pool(lane).connection() as conn, conn.transaction():
        conn.execute("SET LOCAL statement_timeout = '5s'")
        if restricted:
            conn.execute("SET LOCAL ROLE oracle_ops")
            conn.execute("SELECT set_config('ops.employee_id', %s, true)",
                         (str(employee_id) if employee_id is not None else "",))
        yield conn


@contextmanager
def ledger_access(conn: psycopg.Connection[TupleRow]) -> Iterator[None]:
    """Scope trusted ledger operations that have no oracle_ops grant to a savepoint."""
    with conn.transaction():
        row = conn.execute("SELECT current_user = 'oracle_ops'").fetchone()
        restricted = row == (True,)
        if restricted:
            conn.execute("SET LOCAL ROLE NONE")
        yield
        if restricted:
            conn.execute("SET LOCAL ROLE oracle_ops")


def close_pools() -> None:
    with _pool_lock:
        pools = list(_pools.values())
        _pools.clear()
    for pool in pools:
        pool.close()
