# mypy: disallow_any_generics, disallow_subclassing_any, disallow_untyped_calls
# mypy: disallow_untyped_defs, disallow_incomplete_defs, check_untyped_defs, disallow_untyped_decorators
# mypy: warn_redundant_casts, warn_unused_ignores, warn_return_any, no_implicit_reexport
# mypy: strict_equality, extra_checks, allow_redefinition
"""Apply the operational schema with `python -m ops.migrate`."""

import hashlib
import time
from pathlib import Path

from ops.db import connect

SQL_DIR = Path(__file__).with_name("sql")


def migrate(dsn: str | None = None, *, replay_all: bool = False) -> None:
    """Apply and record changed files atomically under a transaction advisory lock."""
    with connect(dsn) as conn:
        conn.execute("SET LOCAL lock_timeout = '30s'")
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ops.migrate'))")
        recorded: dict[str, str] = {}
        if conn.execute("SELECT to_regclass('ops.schema_file')").fetchone() != (None,):
            recorded = dict(conn.execute("SELECT name, sha256 FROM ops.schema_file"))
        for path in sorted(SQL_DIR.glob("*.sql")):
            statement = path.read_text(encoding="utf-8")
            digest = hashlib.sha256(statement.encode()).hexdigest()
            if not replay_all and recorded.get(path.name) == digest:
                continue
            started = time.monotonic()
            conn.execute(statement)
            conn.execute(
                "INSERT INTO ops.schema_file (name, sha256, elapsed_ms) VALUES (%s, %s, %s) "
                "ON CONFLICT (name) DO UPDATE SET sha256 = EXCLUDED.sha256, "
                "applied_at = now(), elapsed_ms = EXCLUDED.elapsed_ms",
                (path.name, digest, round((time.monotonic() - started) * 1000)),
            )


if __name__ == "__main__":
    migrate()
