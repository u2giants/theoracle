# mypy: disallow_any_generics, disallow_subclassing_any, disallow_untyped_calls
# mypy: disallow_untyped_defs, disallow_incomplete_defs, check_untyped_defs, disallow_untyped_decorators
# mypy: warn_redundant_casts, warn_unused_ignores, warn_return_any, no_implicit_reexport
# mypy: strict_equality, extra_checks, allow_redefinition
"""Connections for Oracle's operational database."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

import psycopg
from psycopg.rows import TupleRow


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
