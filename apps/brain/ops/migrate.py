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


# Runtime tables live here because worker/release changes own no SQL files.
_RUNTIME_SCHEMA = """
ALTER TABLE ops.query_trace ADD COLUMN IF NOT EXISTS recorded_at timestamptz;
ALTER TABLE ops.query_trace ALTER COLUMN recorded_at SET DEFAULT clock_timestamp();
ALTER TABLE ops.job_provider_attempt ADD COLUMN IF NOT EXISTS actual_usd numeric
    CHECK (actual_usd >= 0);

CREATE TABLE IF NOT EXISTS ops.worker_heartbeat (
    instance uuid NOT NULL,
    lane text NOT NULL CHECK (lane IN ('fresh', 'general')),
    image_sha text NOT NULL DEFAULT '',
    checked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (instance, lane)
);
ALTER TABLE ops.worker_heartbeat ADD COLUMN IF NOT EXISTS image_sha text NOT NULL DEFAULT '';
CREATE TABLE IF NOT EXISTS ops.job_checkpoint (
    job_id bigint NOT NULL REFERENCES ops.job(id) ON DELETE CASCADE,
    span_id bigint NOT NULL,
    outcome text NOT NULL CHECK (outcome IN ('dispatching', 'done', 'withdrawn')),
    PRIMARY KEY (job_id, span_id)
);
CREATE TABLE IF NOT EXISTS ops.alert_outbox (
    alert_key text PRIMARY KEY,
    outcome text NOT NULL CHECK (outcome IN ('dispatching', 'delivered', 'unknown', 'suppressed')),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE IF NOT EXISTS ops.workspace_analytics (
    employee_id uuid PRIMARY KEY,
    rights_version bigint NOT NULL,
    snapshot jsonb NOT NULL,
    refreshed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
REVOKE ALL ON ops.worker_heartbeat, ops.job_checkpoint, ops.alert_outbox, ops.workspace_analytics
    FROM PUBLIC, oracle_ops;

CREATE INDEX IF NOT EXISTS evidence_span_trgm_idx
    ON ops.evidence_span USING gin (lower(span_text) public.gin_trgm_ops)
    WHERE span_text IS NOT NULL;
CREATE INDEX IF NOT EXISTS evidence_item_quotable_origin_idx
    ON ops.evidence_item (origin, lower(external_id))
    WHERE origin IN (
        'workspace_doc', 'business_rule', 'clickup_public_task',
        'clickup_doc_restricted', 'uploaded_file_restricted'
    );
CREATE INDEX IF NOT EXISTS evidence_revision_latest_idx
    ON ops.evidence_revision (evidence_id, revision_no DESC);
"""


def migrate(dsn: str | None = None, *, replay_all: bool = False) -> None:
    """Apply and record changed files atomically under a transaction advisory lock."""
    with connect(dsn) as conn:
        conn.execute("SET LOCAL lock_timeout = '30s'")
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('ops.migrate'))")
        recorded: dict[str, str] = {}
        if conn.execute("SELECT to_regclass('ops.schema_file')").fetchone() != (None,):
            recorded = dict(conn.execute("SELECT name, sha256 FROM ops.schema_file"))
        for path in sorted(SQL_DIR.glob("*.sql")):  # Never recurse into decommission.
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

        conn.execute(_RUNTIME_SCHEMA)


if __name__ == "__main__":
    migrate()
