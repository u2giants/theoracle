"""The narrowly scoped connection to POP's shared AI settings database.

The Oracle RPC contract lives in popcre/shared-db migration
20261225153008_oracle_ai_routing_runtime.sql.
"""

import logging
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from time import monotonic
from typing import Any, TypeVar

import psycopg
from psycopg.abc import PQGen
from psycopg.errors import _WaitTimeout

from brain.db import NETWORK_LIMITS

# Public Supabase Root 2021 CA from popcre/shared-db/scripts/certs.
_SUPABASE_ROOT_CA = Path(__file__).with_name("supabase-root-2021.crt")
_TIMEOUT_SECONDS = 5
_Result = TypeVar("_Result")

# Model, provider, task scope, outcome, detail; and the longest text kept of each.
ObservationRow = tuple[str, str, str, str, str | None]
_OBSERVATION_LIMITS = (200, 200, 100, 100, 500)

logger = logging.getLogger(__name__)


class _SharedConnection(psycopg.Connection):
    deadline: float

    def wait(
        self, gen: PQGen[_Result], interval: float = 0.1, timeout: float | None = None,
    ) -> _Result:
        remaining = self.deadline - monotonic()
        if timeout is not None:
            remaining = min(remaining, timeout)
        try:
            if remaining <= 0:
                raise _WaitTimeout("shared database transaction deadline expired")
            return super().wait(gen, interval=interval, timeout=remaining)
        except _WaitTimeout:
            # A stuck pooler may never acknowledge a rollback either.
            self.close()
            raise


def _open(database_url: str) -> _SharedConnection:
    return _SharedConnection.connect(
        database_url,
        connect_timeout=_TIMEOUT_SECONDS,
        sslmode="verify-full",
        sslrootcert=str(_SUPABASE_ROOT_CA),
        prepare_threshold=None,
        **NETWORK_LIMITS,
    )


@contextmanager
def _connect(database_url: str, *, read_only: bool = False) -> Iterator[_SharedConnection]:
    conn = _open(database_url)
    conn.deadline = monotonic() + _TIMEOUT_SECONDS
    with closing(conn), conn:
        conn.read_only = read_only
        # Transaction-local settings work without startup options on a pooler.
        conn.execute("SET LOCAL statement_timeout = '5s'")
        yield conn


def _valid_rows(rows: Any, fields: tuple[str, ...]) -> bool:
    return isinstance(rows, list) and all(
        isinstance(row, dict)
        and all(isinstance(row.get(field), str) and row[field].strip() for field in fields)
        for row in rows
    )


def read_runtime_config(database_url: str) -> dict[str, Any]:
    with _connect(database_url, read_only=True) as conn:
        row = conn.execute("SELECT core.get_oracle_ai_routing()").fetchone()
        config = row[0] if row else None
        if (
            not isinstance(config, dict)
            or not _valid_rows(config.get("assignments"), ("feature_key", "primary_model"))
            or not _valid_rows(
                config.get("provider_rules"), ("model_id", "provider_slug", "task_scope", "status"),
            )
        ):
            raise ValueError("Shared Oracle AI settings returned an invalid configuration")
        try:
            # popcre/shared-db#7623/#7625: per-model endpoint choices from POP Admin.
            routes = conn.execute("SELECT core.get_oracle_ai_model_routes()").fetchone()
            config["model_routes"] = routes[0] if routes else []
        except psycopg.Error as exc:
            if not isinstance(exc, psycopg.errors.UndefinedFunction):
                logger.warning(
                    "shared AI model routes read failed (%s, sqlstate %s); keeping last known routes",
                    type(exc).__name__, exc.sqlstate,
                )
                config["model_routes_failed"] = True
            # Older shared database without the function: keep prefix routing.
            conn.rollback()
        # popcre/shared-db#7645: sealed provider keys from POP Admin.
        keys = conn.execute("SELECT core.get_oracle_ai_provider_keys()").fetchone()
        config["provider_keys"] = keys[0] if keys and isinstance(keys[0], list) else []
        return config


def _observation_text(value: str | None, limit: int) -> str | None:
    # Postgres text cannot hold a NUL character.
    return None if value is None else value[:limit].replace("\x00", "")


class ObservationStore:
    """One reused connection for provider observations; used by one thread only."""

    def __init__(self) -> None:
        self._conn: _SharedConnection | None = None

    def append(self, database_url: str, rows: list[ObservationRow]) -> None:
        """Save every row in one committed statement, or none of them."""
        columns = [
            [_observation_text(value, limit) for value in column]
            for column, limit in zip(
                zip(*rows, strict=True), _OBSERVATION_LIMITS, strict=True,
            )
        ]
        if self._conn is None or self._conn.closed:
            self._conn = _open(database_url)
        conn = self._conn
        conn.deadline = monotonic() + _TIMEOUT_SECONDS
        try:
            with conn.transaction():
                conn.execute("SET LOCAL statement_timeout = '5s'")
                conn.execute(
                    "SELECT count(core.report_oracle_ai_provider_observation("
                    "r.model, r.provider, r.scope, r.outcome, r.detail)) "
                    "FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[], %s::text[]) "
                    "AS r(model, provider, scope, outcome, detail)",
                    columns,
                )
        except BaseException:
            # Never reuse a connection whose state is unknown.
            self._conn = None
            conn.close()
            raise
