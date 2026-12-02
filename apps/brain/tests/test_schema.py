"""Step 1 gate: the cmap schema applies twice cleanly and holds 15 tables."""

from __future__ import annotations

import subprocess
import sys

import psycopg

from brain.config import get_settings

EXPECTED_TABLES = {
    "source",
    "chunk",
    "extraction",
    "mention",
    "entity",
    "entity_alias",
    "relation",
    "community",
    "job",
    "graph_version",
    "open_question",
    "eval_question",
    "eval_run",
    "recommendation",
    "model_seat",
    "employee_flags",
    "resolve_decision",  # added by step 6 (sql/002_resolve.sql)
    "teams_conversation",  # added by step 12 (sql/003_interviews.sql)
    "interview_setting",  # added by step 12 (sql/003_interviews.sql)
    "interview_send",  # added by step 12 (sql/003_interviews.sql)
    "teams_intake",  # added by Teams build-out phase 1 (sql/006_teams_intake.sql)
    "review_flag",  # added by the Map review gate (sql/010_review_flags.sql)
    "translation",  # added by the zh translation sidecar (sql/011_translation.sql)
    "function",  # added by repair step C1 (sql/022_functions.sql)
    "source_function",  # added by repair step C2 (sql/024_function_assignment.sql)
    "chunk_function",  # added by repair step C2 (sql/024_function_assignment.sql)
    "entity_function",  # added by repair step C2 (sql/024_function_assignment.sql)
    "correction",  # added by repair step G1 (sql/026_corrections.sql)
    "correction_note",  # added by sql/042_employee_corrections.sql
    "source_version",  # added by repair step D2 (sql/028_source_versions.sql)
    "process_flow",  # added by repair step E2 (sql/033_process_flows.sql)
    "flow_step",  # added by repair step E2 (sql/033_process_flows.sql)
    "contradiction",  # added by repair step D3 (sql/032_contradictions.sql)
    "interview_conversation",  # added by #604 (sql/034_interview_conversation.sql)
    "interview_turn",  # added by #604 (sql/034_interview_conversation.sql)
    "intake_item",  # added by #607 (sql/036_message_intake.sql)
    "intake_thread",  # added by #607 (sql/036_message_intake.sql)
    "transcript_candidate",  # sql/042_meeting_transcript.sql
    "colab_lease",  # added by #664 (sql/039_colab_leases.sql)
    "colab_lease_item",  # added by #664 (sql/039_colab_leases.sql)
    "worker_setting",  # added by #734 (sql/045_worker_drain.sql)
    "connector_state",  # added by #768 step 1.1 (sql/046_continuous_intake_connectors.sql)
    "intake_roster",  # added by #768 step 1.1 (sql/046_continuous_intake_connectors.sql)
}


def run_migrate() -> None:
    """Run ``python -m brain.migrate`` as its own process and require success."""
    result = subprocess.run(
        [sys.executable, "-m", "brain.migrate"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_migrate_runs_twice_without_error() -> None:
    """``python -m brain.migrate`` succeeds on a fresh database and again."""
    run_migrate()
    run_migrate()


def test_migrate_replays_cleanly_with_widened_constraint_rows() -> None:
    """Re-running ``migrate`` must not narrow CHECK constraints broadened in later files."""
    run_migrate()
    settings = get_settings()
    src_id = "00000000-0000-4000-8000-000000000777"
    chk_id = "00000000-0000-4000-8000-000000000778"
    with psycopg.connect(settings.database_url, connect_timeout=5) as conn:
        conn.execute(
            "INSERT INTO cmap.source "
            "(id, kind, title, original_filename, storage_path, sha256, bytes, read_state, origin, date_origin, ingest_tier, map_eligible) "
            "VALUES (%s, 'transcript', 't', 't.json', 'cmap/t.json', 'sha', 10, 'read', 'email', 'message_record', 'rag_only', false)",
            (src_id,),
        )
        conn.execute(
            "INSERT INTO cmap.chunk (id, source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, %s, 0, '{}'::jsonb, 'body', 1)",
            (chk_id, src_id),
        )
        conn.execute(
            "INSERT INTO cmap.extraction (chunk_id, stage, prompt_hash, model, payload) "
            "VALUES (%s, 'contradiction', 'h1', 'm1', '{}'::jsonb)",
            (chk_id,),
        )
        conn.execute(
            "INSERT INTO cmap.model_seat (stage, model) "
            "VALUES ('relations_messages', 'openai/gpt-6-luna'), ('intake_gate', 'openai/gpt-6-luna') "
            "ON CONFLICT (stage) DO UPDATE SET model = EXCLUDED.model"
        )
        conn.commit()
    run_migrate()


def test_all_tables_exist() -> None:
    """information_schema lists exactly the cmap tables (15 from step 1, plus step 6's resolve_decision and step 12's interview tables)."""
    run_migrate()
    settings = get_settings()
    with psycopg.connect(settings.database_url, connect_timeout=5) as conn:
        rows = conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'cmap' AND table_type = 'BASE TABLE'"
        ).fetchall()
    found = {name for (name,) in rows}
    assert found == EXPECTED_TABLES


def test_service_start_applies_schema_before_worker(monkeypatch) -> None:
    """The service applies the schema first; a failure stops the start-up."""
    import pytest

    from brain import __main__ as entry

    order: list[str] = []
    monkeypatch.setattr(entry, "migrate", lambda: order.append("migrate"))
    monkeypatch.setattr(entry, "run_worker", lambda stop: order.append("worker"))
    monkeypatch.setattr(entry.uvicorn, "run", lambda *a, **k: order.append("serve"))
    entry.main()
    assert order[0] == "migrate" and "serve" in order

    def _boom() -> None:
        raise RuntimeError("database unreachable")

    order.clear()
    monkeypatch.setattr(entry, "migrate", _boom)
    with pytest.raises(RuntimeError):
        entry.main()
    assert order == []


def test_046_connectors_seeded_roster_empty_and_retraction_columns(db) -> None:
    """Fresh defaults and status, cursor, and roster data survive a replay."""
    from pathlib import Path

    import pytest

    migration = Path(__file__).resolve().parents[1] / "brain/sql/046_continuous_intake_connectors.sql"
    origins = dict(db.execute("SELECT origin, status FROM cmap.connector_state"))
    assert origins == dict.fromkeys(("clickup", "teams_chat", "email"), "healthy")
    assert db.execute("SELECT count(*) FROM cmap.intake_roster").fetchone() == (0,)

    first = "00000000-0000-4000-8000-000000000001"
    second = "00000000-0000-4000-8000-000000000002"
    insert = "INSERT INTO cmap.intake_roster (employee_id, email) VALUES (%s, %s)"
    db.execute(insert, (first, "Staff@example.invalid"))
    with pytest.raises(psycopg.errors.UniqueViolation), db.transaction():
        db.execute(insert, (second, " staff@example.invalid "))
    with pytest.raises(psycopg.errors.CheckViolation), db.transaction():
        db.execute("UPDATE cmap.intake_roster SET origins = ARRAY['slack']")

    advance = "SELECT cmap.advance_connector_watermark('email', %s, %s)"
    db.execute(advance, (first, "2026-01-03"))
    db.execute(advance, (second, "2026-01-02"))
    db.execute(advance, (first, "2026-01-01"))
    db.execute("UPDATE cmap.connector_state SET status = 'paused' WHERE origin = 'email'")
    # Replay in the same transaction so the fixture rolls back all sample data.
    db.execute(migration.read_text())
    assert db.execute(
        "SELECT status, watermark_at = '2026-01-03'::timestamptz, "
        "(cursor ->> %s)::timestamptz = '2026-01-03'::timestamptz, "
        "(cursor ->> %s)::timestamptz = '2026-01-02'::timestamptz "
        "FROM cmap.connector_state WHERE origin = 'email'",
        (first, second),
    ).fetchone() == ("paused", True, True, True)
    assert db.execute("SELECT employee_id::text FROM cmap.intake_roster").fetchall() == [(first,)]
    index = db.execute(
        "SELECT to_regclass('cmap.intake_roster_active_employee_idx') IS NOT NULL"
    ).fetchone()
    assert index == (True,)
    cols = set(db.execute(
        "SELECT table_name, column_name, data_type, is_nullable, column_default "
        "FROM information_schema.columns WHERE table_schema = 'cmap' "
        "AND table_name IN ('source', 'intake_item') AND column_name IN ('retracted_at', 'suppress_recollect')"
    ))
    assert cols == {
        ("source", "retracted_at", "timestamp with time zone", "YES", None),
        ("intake_item", "retracted_at", "timestamp with time zone", "YES", None),
        ("intake_item", "suppress_recollect", "boolean", "NO", "false"),
    }


def test_046_sql_carries_no_email_literals() -> None:
    """The public 046 migration never commits staff emails (roster is seeded at runtime)."""
    import re
    from pathlib import Path

    sql = (
        Path(__file__).resolve().parents[1]
        / "brain/sql/046_continuous_intake_connectors.sql"
    ).read_text()
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", sql)
