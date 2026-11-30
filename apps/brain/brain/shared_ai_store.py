"""The narrowly scoped connection to POP's shared AI settings database."""

from typing import Any

import psycopg


def _connect(database_url: str) -> psycopg.Connection:
    return psycopg.connect(
        database_url,
        connect_timeout=5,
        sslmode="verify-full",
        sslrootcert="system",
        prepare_threshold=None,
    )


def read_runtime_config(database_url: str) -> dict[str, Any]:
    with _connect(database_url) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        row = conn.execute("SELECT core.get_oracle_ai_routing()").fetchone()
        if row is None or not isinstance(row[0], dict):
            raise ValueError("Shared Oracle AI settings returned an invalid configuration")
        return row[0]


def append_provider_observation(
    database_url: str, model: str, provider: str, scope: str,
    outcome: str, detail: str | None,
) -> None:
    with _connect(database_url) as conn:
        conn.execute(
            "SELECT core.report_oracle_ai_provider_observation(%s, %s, %s, %s, %s)",
            (model, provider, scope, outcome, detail),
        )
