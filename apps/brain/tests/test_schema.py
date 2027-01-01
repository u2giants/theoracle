"""Step 1 gate: the cmap schema applies twice cleanly and holds 15 tables."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import psycopg

from brain.config import get_settings
from brain.migrate import SQL_DIR

EXPECTED_TABLES = {
    "entity_recount",  # added by #1920 (sql/112_entity_recount.sql)
    "entity_repair",  # added by #520 G3 (sql/164_entity_repair.sql)
    "schema_file",  # added by #2104 (brain/migrate.py)
    "passage_signature",  # added by #1920 (sql/095_passage_signatures.sql)
    "passage_vector",  # added by #1920 (sql/095_passage_signatures.sql)
    "chunk_passage",  # added by #1920 (sql/095_passage_signatures.sql)
    "passage_backfill",  # added by #1920 (sql/095_passage_signatures.sql)
    "email_conversation_alias",  # added by #768 B3 (sql/085_email_conversation_alias.sql)
    "understanding_correction",  # added by #768 R1.4 (sql/084_r1_corrections_and_stage_timing.sql)
    "stage_timing_finding",  # added by #768 R1.7 (sql/084_r1_corrections_and_stage_timing.sql)
    "party",  # added by #768 R1 (sql/083_party_roles_and_exchange_readings.sql)
    "entity_vector",  # added by #1920 (sql/158_entity_vector_copy.sql)
    "entity_vector_backfill",  # added by #1920 (sql/158_entity_vector_copy.sql)
    "entity_signature",  # added by #1920 (sql/161_entity_signature.sql)
    "entity_signature_backfill",  # added by #1920 (sql/161_entity_signature.sql)
    "party_alias",  # added by #768 R1 follow-up (sql/085_party_aliases.sql)
    "exchange_reading",  # added by #768 R1 (sql/083_party_roles_and_exchange_readings.sql)
    "source_parent_link",  # added by #768 (sql/064_clickup_content_recovery.sql)
    "clickup_content_item",  # added by #768 (sql/064_clickup_content_recovery.sql)
    "openai_batch_item",  # added by #993 (sql/063_openai_batch_item.sql)
    "private_check",  # added by #520 (sql/153_private_check.sql)
    "question_list_key",  # added by #1920 (sql/197_question_list_key.sql)
    "question_list_before_names",  # undo copy, #1920 (sql/204_question_names.sql)
    "held_report",  # added by #1921 (sql/160_held_reports.sql)
    "flex_result_cache",  # added by #768 (sql/077_flex_result_cache.sql)
    "clickup_process_capture",
    "clickup_task_event",  # added by #768 (sql/055_clickup_task_path.sql)
    "clickup_webhook",
    "conformance_rule",
    "process_reality_snapshot",
    "source",
    "chunk",
    "extraction",
    "mention",
    "entity",
    "entity_alias",
    "relation",
    "community",
    "community_clustering",
    "job",
    "graph_version",
    "open_question",
    "eval_question",
    "eval_run",
    "recommendation",
    "model_seat",
    "model_route_guard",  # added by #1751 (sql/081_model_route_guard.sql)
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
    "spending_report",  # added by #520, Q202 (sql/183_spending_report.sql)
    "relation_fact",  # added by #1920 (sql/113_relation_fact.sql)
    "relation_fact_dirty",  # added by #1920 (sql/113_relation_fact.sql)
    "chunk_kind",  # added by #1920 (sql/105_chunk_kind.sql)
    "process_flow",  # added by repair step E2 (sql/033_process_flows.sql)
    "flow_step",  # added by repair step E2 (sql/033_process_flows.sql)
    "contradiction",  # added by repair step D3 (sql/032_contradictions.sql)
    "interview_conversation",  # added by #604 (sql/034_interview_conversation.sql)
    "interview_turn",  # added by #604 (sql/034_interview_conversation.sql)
    "intake_item",  # added by #607 (sql/036_message_intake.sql)
    "intake_item_revision",  # added by #3325 (sql/207_intake_item_revisions.sql)
    "mail_occurrence",  # B1 #768 (sql/067)
    "message_file",  # B3 #768 (sql/069)
    "mail_folder_cursor",  # B1 #768 (sql/067)
    "mailbox_freshness",  # B1 #768 (sql/067)
    "rights_version",  # B1 #768 (sql/067)
    "intake_thread",  # added by #607 (sql/036_message_intake.sql)
    "transcript_candidate",  # sql/042_meeting_transcript.sql
    "colab_lease",  # added by #664 (sql/039_colab_leases.sql)
    "colab_lease_item",  # added by #664 (sql/039_colab_leases.sql)
    "worker_process",
    "worker_setting",  # added by #734 (sql/045_worker_drain.sql)
    "connector_state",  # added by #768 step 1.1 (sql/046_continuous_intake_connectors.sql)
    "intake_roster",  # added by #768 step 1.1 (sql/046_continuous_intake_connectors.sql)
    "structured_mapping",  # by context-layer Step 2.2 (sql/047_structured_mappings.sql)
    "process_object",  # by context-layer Step 2.3 (047)
    "process_event",  # by context-layer Step 2.3 (047)
    "process_event_object",  # by context-layer Step 2.3 (047)
    "process_object_link",  # by context-layer Step 2.3 (047)
    "process_coverage",  # by context-layer Step 2.3 (047)
    "person_role_map",  # added by #768 Step 3.1 (sql/048_role_lifting_and_authority_rules.sql)
    "authority_rule",  # added by #768 Step 3.2 (sql/048_role_lifting_and_authority_rules.sql)
    "decision_record",  # added by #768 Step 4.1 (sql/049_decision_precedents.sql)
    "proactive_job",  # added by #768 Step 8.1 (sql/052_proactive_and_usage_learnings.sql)
    "proactive_run",  # added by #768 Step 8.1 (sql/052_proactive_and_usage_learnings.sql)
    "usage_learning",  # added by #768 Step 8.2 (sql/052_proactive_and_usage_learnings.sql)
    "company_constitution",  # added by #768 Step 6.1 (sql/051_constitution_and_glossary.sql)
    "business_term",  # added by #768 Step 6.1 (sql/051_constitution_and_glossary.sql)
    "mcp_usage",  # added by #768 Step 7.1 (sql/051_constitution_and_glossary.sql)
    "relation_cardinality",  # added by #768 Step 3.3 (sql/048_role_lifting_and_authority_rules.sql)
    "answer_trace",  # added by #768 Step 5.1/5.2 (sql/050_hybrid_lexical_and_trace.sql)
    "eval_approver",  # added by #768 Step 5.5 (sql/050_hybrid_lexical_and_trace.sql)
    "metric_def",  # added by #520 J1 (sql/101_metrics.sql)
    "metric_value",  # added by #520 J1 (sql/101_metrics.sql)
    "insight",  # added by #520 I1 (sql/102_insights.sql)
    "recommendation_event",  # added by #520 I3 (sql/130_recommendation_follow_up.sql)
    "recommendation_check",  # added by #520 I3 (sql/130_recommendation_follow_up.sql)
    "commitment",  # added by #520 I7 (sql/134_meeting_commitments.sql)
    "sample_delay",  # added by #2197 (sql/121_sample_delay.sql)
    "ai_cost_daily",  # added by #520 H5 (sql/125_ai_cost_daily.sql)
    "google_free_day",  # added by #3071 (sql/189_google_free_day.sql)
    "gap",  # added by #520 F1 (sql/103_gaps.sql)
    "function_coverage",  # added by #520 F6 (sql/103_gaps.sql)
    "conversation",  # added by #520 H4 (sql/104_conversations.sql)
    "conversation_turn",  # added by #520 H4 (sql/104_conversations.sql)
    "answer_feedback",  # added by #520 G4 (sql/120_answer_feedback.sql)
    "rollup_change",  # added by #1920 (sql/190_rollup_change.sql)
    "removed_mention",  # added by #2586 (sql/193_removed_names.sql)
    "removed_entity",  # added by #2586 (sql/193_removed_names.sql)
    "removed_entity_alias",  # added by #2586 (sql/193_removed_names.sql)
    "removed_resolve_decision",  # added by #2586 (sql/193_removed_names.sql)
    "conversation_messages",  # added by #3159 (sql/191_conversation_messages.sql)
    "standing_rule",  # added by #768 (sql/192_standing_rule.sql)
    "standing_rule_text",  # added by #768 (sql/192_standing_rule.sql)
    "decision_repeat",  # added by #768 (sql/192_standing_rule.sql)
}


# Setup files that share a number today (the text before the first underscore).
# Each pair predates the rule; a new setup file takes a number nothing else uses.
KNOWN_DUPLICATE_NUMBERS: dict[str, frozenset[str]] = {
    "042": frozenset({"042_employee_corrections.sql", "042_meeting_transcript.sql"}),
    "063": frozenset({"063_entity_embedding_ivfflat.sql", "063_openai_batch_item.sql"}),
    "065": frozenset(
        {"065_clickup_content_recovery.sql", "065_harden_relation_status_guard.sql"}
    ),
    "067": frozenset(
        {"067_mail_copies_and_continuity.sql", "067_worker_drain_owner.sql"}
    ),
    "081": frozenset(
        {"081_model_route_guard.sql", "081_retire_unbounded_mention_index.sql"}
    ),
    "085": frozenset(
        {
            "085_email_conversation_alias.sql",
            "085_extraction_function_prompt_chunk_index.sql",
            "085_party_aliases.sql",
        }
    ),
    "097": frozenset({"097_entity_name_scan_index.sql", "097_eval_draft_evidence.sql"}),
    "098": frozenset(
        {"098_entity_long_name_index.sql", "098_message_file_inline_index.sql"}
    ),
    "102": frozenset({"102_insights.sql", "102_source_search_only_origin_index.sql"}),
    "104": frozenset({"104_conversations.sql", "104_mention_vacuum_upkeep.sql"}),
    "106": frozenset({"106_intake_thread_ingested_at.sql", "106_question_sources.sql"}),
}


def run_migrate(replay_all: bool = False) -> None:
    """Run ``python -m brain.migrate`` as its own process and require success.

    ``replay_all`` sets BRAIN_MIGRATE_REPLAY_ALL so every setup file runs again.
    """
    env = {**os.environ, "BRAIN_MIGRATE_REPLAY_ALL": "true"} if replay_all else None
    result = subprocess.run(
        [sys.executable, "-m", "brain.migrate"],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr


def test_migrate_runs_twice_without_error() -> None:
    """``python -m brain.migrate`` succeeds on a fresh database and again."""
    run_migrate()
    run_migrate(replay_all=True)


def test_correction_roster_seeds_only_when_permission_is_added(db) -> None:
    from brain.migrate import SQL_DIR

    employee_id = "00000000-0000-4000-8000-000000000779"
    db.execute(
        "INSERT INTO public.employees (id, email) VALUES (%s, 'ikereki@popcre.com')",
        (employee_id,),
    )
    db.execute("ALTER TABLE cmap.employee_flags DROP COLUMN can_correct")
    sql = (SQL_DIR / "042_employee_corrections.sql").read_text()
    db.execute(sql)
    assert db.execute(
        "SELECT can_correct FROM cmap.employee_flags WHERE employee_id = %s", (employee_id,)
    ).fetchone() == (True,)

    db.execute("UPDATE cmap.employee_flags SET can_correct = false")
    db.execute(sql)
    assert db.execute(
        "SELECT can_correct FROM cmap.employee_flags WHERE employee_id = %s", (employee_id,)
    ).fetchone() == (False,)
    db.rollback()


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
    run_migrate(replay_all=True)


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
    # #1920: whole-table work must never come before the API.
    monkeypatch.setattr(entry, "after_start_up", lambda: None)
    monkeypatch.setattr(entry, "run_worker", lambda stop: order.append("worker"))
    monkeypatch.setattr(entry, "_serve", lambda _stop: order.append("serve"))
    entry.main()
    assert order[0] == "migrate" and "serve" in order

    def _boom() -> None:
        raise RuntimeError("database unreachable")

    order.clear()
    monkeypatch.setattr(entry, "migrate", _boom)
    with pytest.raises(RuntimeError):
        entry.main()
    assert order == []


def test_046_connectors_seeded_roster_empty_and_retraction_columns() -> None:
    """046 seeds the three connector origins, ships no roster rows, and adds retraction columns."""
    run_migrate()
    run_migrate(replay_all=True)
    settings = get_settings()
    with psycopg.connect(settings.database_url, connect_timeout=5) as conn:
        origins = {
            r[0]
            for r in conn.execute(
                "SELECT origin FROM cmap.connector_state WHERE status = 'healthy'"
            ).fetchall()
        }
        cols = {
            (t, c)
            for t, c in conn.execute(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema = 'cmap' AND column_name IN ('retracted_at', 'suppress_recollect')"
            ).fetchall()
        }
        default = conn.execute(
            "SELECT is_nullable, column_default FROM information_schema.columns "
            "WHERE table_schema = 'cmap' AND table_name = 'intake_item' "
            "AND column_name = 'suppress_recollect'"
        ).fetchone()
    assert default == ("NO", "false")
    sql = (
        next((Path(__file__).resolve().parents[1] / "brain" / "sql").glob("046_*.sql"))
        .read_text()
        .lower()
    )
    assert "insert into cmap.intake_roster" not in sql
    assert {"clickup", "teams_chat", "email"} <= origins
    assert {
        ("source", "retracted_at"),
        ("intake_item", "retracted_at"),
        ("intake_item", "suppress_recollect"),
    } <= cols


def test_046_sql_carries_no_email_literals() -> None:
    """The public 046 migration never commits staff emails (roster is seeded at runtime)."""
    import re
    from pathlib import Path

    sql = (
        Path(__file__).resolve().parents[1]
        / "brain/sql/046_continuous_intake_connectors.sql"
    ).read_text()
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", sql)


def test_sql_numbers_are_unique() -> None:
    """Each setup file number is used once, except the pairs listed above."""
    names_by_number: dict[str, set[str]] = {}
    for path in SQL_DIR.glob("*.sql"):
        number = path.name.split("_", 1)[0]
        names_by_number.setdefault(number, set()).add(path.name)
    found = {
        number: frozenset(names)
        for number, names in names_by_number.items()
        if len(names) > 1
    }
    assert found == KNOWN_DUPLICATE_NUMBERS, (
        "pick the next unused number for a new setup file"
    )


def test_retired_indexes_absent_and_replacements_intact() -> None:
    """After full migration replay, retired indexes are absent and replacements remain."""
    run_migrate()
    run_migrate(replay_all=True)
    settings = get_settings()
    retired = {
        "entity_embedding_ivfflat_idx",
        "mention_entity_idx",
        "mail_occurrence_item_idx",
    }
    replacements = {
        "entity_embedding_bq_hnsw_idx",
        "mention_entity_chunk_idx",
        "mail_occurrence_every_copy_idx",
    }
    with psycopg.connect(settings.database_url, connect_timeout=5) as conn:
        rows = conn.execute(
            "SELECT indexname FROM pg_indexes "
            "WHERE schemaname = 'cmap' AND indexname = ANY(%s)",
            (sorted(retired | replacements),),
        ).fetchall()
    found = {name for (name,) in rows}
    assert retired.isdisjoint(found)
    assert replacements <= found


def _plan_walk(node: dict) -> tuple[set[str], set[str]]:
    """Collect ``(node_types, index_names)`` across a Postgres JSON EXPLAIN tree."""
    types = {str(node.get("Node Type", ""))}
    indexes = {str(node["Index Name"])} if "Index Name" in node else set()
    for child in node.get("Plans") or ():
        child_types, child_indexes = _plan_walk(child)
        types |= child_types
        indexes |= child_indexes
    return types, indexes


def test_title_and_merge_fk_indexes_exist_and_are_used() -> None:
    """#2666: new concurrent indexes exist, are valid, and are chosen after ANALYZE."""
    run_migrate()
    expected = {
        "source_title_btree_idx",
        "source_title_trgm_idx",
        "process_event_actor_person_idx",
        "process_event_actor_role_idx",
        "decision_record_subject_entity_idx",
        "process_event_object_entity_idx",
    }
    settings = get_settings()
    with psycopg.connect(settings.database_url, connect_timeout=5) as conn:
        rows = conn.execute(
            "SELECT c.relname, i.indisvalid "
            "FROM pg_index i "
            "JOIN pg_class c ON c.oid = i.indexrelid "
            "JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'cmap' AND c.relname = ANY(%s)",
            (sorted(expected),),
        ).fetchall()
        assert {name: valid for name, valid in rows} == dict.fromkeys(expected, True)
        try:
            conn.execute(
                "INSERT INTO cmap.entity (id, entity_type, canonical_name) "
                "SELECT ('00000000-0000-4000-9000-' || lpad(to_hex(g), 12, '0'))::uuid, "
                "'Person', 'idx-plan-ent-' || g "
                "FROM generate_series(1, 3000) AS g"
            )
            conn.execute(
                "INSERT INTO cmap.source "
                "(id, kind, title, storage_path, sha256, bytes, read_state) "
                "SELECT ('00000000-0000-4000-b000-' || lpad(to_hex(g), 12, '0'))::uuid, "
                "'text', "
                "CASE WHEN g = 1 THEN 'zxqvbm target doc' "
                "ELSE 'idx-plan-doc-' || g || '-' || repeat('p', 160) END, "
                "'cmap/idx-plan/' || g, 'idx-plan-sha-' || g, 160, 'read' "
                "FROM generate_series(1, 3000) AS g"
            )
            conn.execute(
                "INSERT INTO cmap.chunk (id, source_id, ordinal, locator, text, token_count) "
                "SELECT ('00000000-0000-4000-c000-' || lpad(to_hex(g), 12, '0'))::uuid, "
                "'00000000-0000-4000-b000-000000000001'::uuid, g, '{}'::jsonb, "
                "'idx-plan-chunk-' || g, 1 "
                "FROM generate_series(1, 3000) AS g"
            )
            conn.execute(
                "INSERT INTO cmap.process_event "
                "(id, activity, occurred_at, actor_person_entity_id, actor_role_entity_id, "
                "origin, scope_key, source_id, chunk_id, external_event_key, quote) "
                "SELECT ('00000000-0000-4000-a000-' || lpad(to_hex(g), 12, '0'))::uuid, "
                "'act', now(), "
                "('00000000-0000-4000-9000-' || lpad(to_hex(g), 12, '0'))::uuid, "
                "('00000000-0000-4000-9000-' || lpad(to_hex(g), 12, '0'))::uuid, "
                "'clickup', 'idx-plan', "
                "'00000000-0000-4000-b000-000000000001'::uuid, "
                "('00000000-0000-4000-c000-' || lpad(to_hex(g), 12, '0'))::uuid, "
                "'idx-plan-evt-' || g, 'q-' || repeat('e', 160) "
                "FROM generate_series(1, 3000) AS g"
            )
            conn.execute(
                "INSERT INTO cmap.decision_record "
                "(id, kind, title, summary, subject_entity_id, source_id, chunk_id, "
                "quote, confidence) "
                "SELECT ('00000000-0000-4000-d000-' || lpad(to_hex(g), 12, '0'))::uuid, "
                "'decision', 't-' || g, 's-' || g, "
                "('00000000-0000-4000-9000-' || lpad(to_hex(g), 12, '0'))::uuid, "
                "'00000000-0000-4000-b000-000000000001'::uuid, "
                "('00000000-0000-4000-c000-' || lpad(to_hex(g), 12, '0'))::uuid, "
                "'q-' || repeat('d', 160), 0.9 "
                "FROM generate_series(1, 3000) AS g"
            )
            conn.execute(
                "INSERT INTO cmap.process_object (scope_key, object_type, object_key) "
                "VALUES ('idx-plan', 'order', 'ord-1') ON CONFLICT DO NOTHING"
            )
            conn.execute(
                "INSERT INTO cmap.process_event_object "
                "(event_id, scope_key, object_type, object_key, entity_id, qualifier) "
                "SELECT ('00000000-0000-4000-a000-' || lpad(to_hex(g), 12, '0'))::uuid, "
                "'idx-plan', 'order', 'ord-1', "
                "('00000000-0000-4000-9000-' || lpad(to_hex(g), 12, '0'))::uuid, "
                "'subject' "
                "FROM generate_series(1, 3000) AS g"
            )
            conn.commit()
            # Flush the GIN pending list and refresh stats (mirrors live
            # CREATE INDEX CONCURRENTLY, which builds without pending pages).
            conn.autocommit = True
            conn.execute(
                "VACUUM ANALYZE cmap.source, cmap.process_event, "
                "cmap.decision_record, cmap.process_event_object"
            )
            target_ent = "00000000-0000-4000-9000-000000000001"
            dest_ent = "00000000-0000-4000-9000-000000000002"
            checks = (
                (
                    "source_title_trgm_idx",
                    "EXPLAIN (FORMAT JSON) SELECT s.id FROM cmap.source s "
                    "WHERE s.title ILIKE %s",
                    ("%zxqvbm%",),
                ),
                (
                    "source_title_btree_idx",
                    "EXPLAIN (FORMAT JSON) SELECT s.title FROM cmap.source s "
                    "WHERE s.title = ANY(%s::text[]) GROUP BY s.title",
                    (["zxqvbm target doc"],),
                ),
                (
                    "process_event_actor_person_idx",
                    "EXPLAIN (FORMAT JSON) UPDATE cmap.process_event "
                    "SET actor_person_entity_id = %s WHERE actor_person_entity_id = %s",
                    (dest_ent, target_ent),
                ),
                (
                    "process_event_actor_role_idx",
                    "EXPLAIN (FORMAT JSON) UPDATE cmap.process_event "
                    "SET actor_role_entity_id = %s WHERE actor_role_entity_id = %s",
                    (dest_ent, target_ent),
                ),
                (
                    "decision_record_subject_entity_idx",
                    "EXPLAIN (FORMAT JSON) UPDATE cmap.decision_record "
                    "SET subject_entity_id = %s WHERE subject_entity_id = %s",
                    (dest_ent, target_ent),
                ),
                (
                    "process_event_object_entity_idx",
                    "EXPLAIN (FORMAT JSON) UPDATE cmap.process_event_object "
                    "SET entity_id = %s WHERE entity_id = %s",
                    (dest_ent, target_ent),
                ),
            )
            failures: list[str] = []
            for idx_name, sql, params in checks:
                plan = conn.execute(sql, params).fetchone()[0][0]["Plan"]
                node_types, used_indexes = _plan_walk(plan)
                if idx_name not in used_indexes or "Seq Scan" in node_types:
                    failures.append(f"{idx_name}: {plan}")
            assert not failures, "\n".join(failures)
        finally:
            conn.rollback()
            conn.autocommit = True
            conn.execute(
                "DELETE FROM cmap.process_event_object WHERE scope_key = 'idx-plan'"
            )
            conn.execute(
                "DELETE FROM cmap.process_object WHERE scope_key = 'idx-plan'"
            )
            conn.execute(
                "DELETE FROM cmap.source "
                "WHERE id >= '00000000-0000-4000-b000-000000000000'::uuid "
                "AND id <= '00000000-0000-4000-b000-ffffffffffff'::uuid"
            )
            conn.execute(
                "DELETE FROM cmap.entity "
                "WHERE id >= '00000000-0000-4000-9000-000000000000'::uuid "
                "AND id <= '00000000-0000-4000-9000-ffffffffffff'::uuid"
            )


def test_waiting_short_numbers_have_their_own_index() -> None:
    """#1920: the check of every resolve run reads the short numbers, not all waiting names."""
    from brain.resolve.waiting import _TOLD_SQL, NUMBER_TYPES

    run_migrate()
    with psycopg.connect(get_settings().database_url, connect_timeout=5) as conn:
        conn.execute("SET LOCAL lock_timeout = '10s'")
        # On an almost empty table any other index can look cheaper.
        for (name,) in conn.execute(
            "SELECT indexrelid::regclass::text FROM pg_index "
            "WHERE indrelid = 'cmap.mention'::regclass AND NOT indisunique "
            "AND indexrelid <> 'cmap.mention_waiting_short_number_idx'::regclass"
        ).fetchall():
            conn.execute(f"DROP INDEX {name}")
        conn.execute("SET LOCAL enable_seqscan = off")
        plan = conn.execute(
            "EXPLAIN (FORMAT JSON) " + _TOLD_SQL, (list(NUMBER_TYPES),)
        ).fetchone()[0][0]["Plan"]
        conn.rollback()
    assert "mention_waiting_short_number_idx" in _plan_walk(plan)[1]


def test_deleting_a_passage_or_a_name_scans_no_large_table() -> None:
    """#2586: each table that points at the deleted row is searched once per row."""
    run_migrate()
    with psycopg.connect(get_settings().database_url, connect_timeout=5) as conn:
        missing = {
            (table, column)
            for table, column in conn.execute(
                "SELECT c.conrelid::regclass::text, a.attname FROM pg_constraint c "
                "JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1] "
                "WHERE c.contype = 'f' "
                "AND c.confrelid IN ('cmap.chunk'::regclass, 'cmap.entity'::regclass) "
                "AND NOT EXISTS (SELECT 1 FROM pg_index i WHERE i.indrelid = c.conrelid "
                "AND i.indisvalid AND i.indkey[0] = a.attnum)"
            ).fetchall()
        }
    # Small tables, or searched only when a name is deleted (under 15 ms each).
    assert missing <= {
        ("cmap.decision_record", "decider_person_entity_id"),
        ("cmap.decision_record", "decider_role_entity_id"),
        ("cmap.flow_step", "performer_entity_id"),
        ("cmap.flow_step", "step_entity_id"),
        ("cmap.flow_step", "system_entity_id"),
        ("cmap.party", "person_entity_id"),
        ("cmap.process_flow", "process_entity_id"),
        ("cmap.person_role_map", "previous_role_entity_id"),
        ("cmap.metric_def", "entity_id"),
    }
