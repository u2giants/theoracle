"""Rehearse the actual GraphRAG drop with committed collector and worker transactions."""

import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import psycopg
import pytest
from conftest import _EMPLOYEE_STUBS_SQL
from psycopg import Connection, sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import TupleRow
from psycopg_pool import ConnectionPool
from test_answer import fake_embeds
from test_ops_revocation_dag import belief

from brain import db as brain_db
from brain import directory_sync, glossary
from brain import migrate as cmap_startup
from brain.config import get_settings
from brain.intake.ingest import store_version
from brain.intake.mail_copies import record_occurrence, remove_occurrence
from brain.migrate import migrate as migrate_cmap
from brain.read.pipeline import handle_read_source
from brain.resolve import parties
from ops.db import connect
from ops.graph_store import Citation, SupportRef
from ops.migrate import SQL_DIR, migrate
from ops.queue import JobLease, PaidResult, Queue, RightsWithdrawn
from ops.triage import ModelProvenance


@pytest.fixture
def post_drop_dsn(monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    base = get_settings().database_url
    assert base
    name = f"oracle_post_drop_{uuid4().hex}"
    dsn = make_conninfo(base, dbname=name)
    with psycopg.connect(base, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        try:
            with (
                ConnectionPool(dsn, min_size=0, max_size=2, open=False) as pool,
                monkeypatch.context() as patch,
            ):
                patch.setattr(brain_db, "_pool", pool)
                patch.setenv("BRAIN_LEGACY_GRAPHRAG_FROZEN", "true")
                patch.setenv("OPENROUTER_API_KEY", "test-openrouter-key")
                get_settings.cache_clear()
                migrate_cmap()
                migrate(dsn)
                with connect(dsn) as conn:
                    conn.execute(_EMPLOYEE_STUBS_SQL)
                    drop = SQL_DIR / "decommission" / "010_drop_retired_cmap_graphrag.sql"
                    conn.execute(drop.read_text(encoding="utf-8"))
                yield dsn
        finally:
            get_settings.cache_clear()
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))


@pytest.mark.usefixtures("post_drop_dsn")
def test_glossary_drift_runs_without_retired_disagreements(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(glossary, "glossary_seat", lambda _cfg: ("intake_gate", "test-model"))
    assert glossary.run_glossary_drift()["passages"] == 0


def test_startup_skips_retired_tables(post_drop_dsn: str, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger=cmap_startup.__name__):
        cmap_startup.after_start_up()
        assert cmap_startup.build_concurrent_indexes() == []

    assert "concurrent index skipped (retired table absent): 093_mention_entity_chunk_index.sql" in caplog.messages
    assert not any(record.levelno >= logging.ERROR for record in caplog.records)
    with connect(post_drop_dsn) as conn:
        assert conn.execute(
            "SELECT to_regclass('cmap.intake_thread_source_idx') IS NOT NULL"
        ).fetchone() == (True,)


@pytest.mark.parametrize("frozen", [True, False])
def test_directory_sync_updates_employee_post_drop(
    post_drop_dsn: str, monkeypatch: pytest.MonkeyPatch, frozen: bool,
) -> None:
    email = "employee@test.invalid"
    rows = [{"email": email, "name": "Updated", "lastname": "Fixture", "roles": ["Test Role"]}]
    monkeypatch.setattr(directory_sync, "fetch_directory_rows", lambda _conn: rows)
    cfg = get_settings().model_copy(update={
        "dflow_directory_sync_enabled": True,
        "dflow_directory_database_url": post_drop_dsn,
        "brain_legacy_graphrag_frozen": frozen,
    })

    counts = directory_sync.run_directory_sync(cfg)
    assert counts["updated"] == 1
    assert counts["entities_created"] == counts["aliases_added"] == counts["roles_lifted"] == 0
    with connect(post_drop_dsn) as conn:
        assert conn.execute(
            "SELECT e.name, r.role_name FROM public.employees e "
            "JOIN public.employee_directory_roles r ON r.employee_id = e.id "
            "WHERE e.email = %s",
            (email,),
        ).fetchall() == [("Updated Fixture", "Test Role")]
        assert directory_sync.seed_directory_entities(conn, rows) == {
            "entities_created": 0, "aliases_added": 0, "aliases_removed": 0,
        }


def test_party_person_lookup_post_drop(
    post_drop_dsn: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Exercise the schema guard even when the legacy freeze is switched off.
    # Use a nested context so teardown restores before post_drop_dsn's patch undoes,
    # avoiding leaking BRAIN_LEGACY_GRAPHRAG_FROZEN=true into later tests.
    with monkeypatch.context() as patch:
        patch.setenv("BRAIN_LEGACY_GRAPHRAG_FROZEN", "false")
        get_settings.cache_clear()
        with connect(post_drop_dsn) as conn:
            assert conn.execute(
                "SELECT to_regclass('cmap.entity_alias'), to_regclass('cmap.entity')"
            ).fetchone() == (None, None)
            assert parties._person_entity(conn, str(uuid4())) == (None, "")
    get_settings.cache_clear()


@pytest.mark.usefixtures("storage")
@pytest.mark.parametrize("folder", ["missing", "junk_or_deleted"])
def test_withdrawal_succeeds_post_drop_and_blocks_inflight_job(
    post_drop_dsn: str, monkeypatch: pytest.MonkeyPatch, folder: str,
) -> None:
    dsn = post_drop_dsn
    now = datetime.now(UTC)
    body = "Synthetic operational mail about a late Sample."
    with connect(dsn) as conn:
        assert conn.execute(
            """SELECT to_regclass('cmap.held_report'), to_regclass('cmap.entity'),
                      to_regclass('cmap.mention'), to_regclass('cmap.relation')"""
        ).fetchone() == (None, None, None, None)
        for copy in ("first", "last"):
            item_id = record_occurrence(
                conn, tenant_id="fixture", mailbox="mailbox", provider_id=copy,
                internet_id="<post-drop@example.test>", thread_key="thread",
                sender=None, subject="Fixture", sent_at=now, body_text=body,
                folder_id="inbox", allowed_employee_ids=[], observed_at=now,
            )
        source_id = store_version(
            conn, json.dumps([{"speaker": "Fixture", "text": body}]).encode(),
            origin="email", key="thread", title="Fixture", day=now.date(),
            routing=("full", True), audience=("workspace", [], None),
        )
        conn.execute(
            """INSERT INTO cmap.intake_thread (origin, thread_key, source_id, verdict, item_count)
               VALUES ('email', 'thread', %s, 'kept', 1)""",
            (source_id,),
        )
        assert remove_occurrence(
            conn, "fixture", "mailbox", "first", reason="folder_removal", evidence={"folder": folder},
        ) == "copy_removed"
        row = conn.execute(
            """SELECT i.id, r.id, s.id, o.independence_key
               FROM ops.evidence_item i JOIN ops.evidence_revision r ON r.evidence_id = i.id
               JOIN ops.evidence_span s ON s.evidence_id = i.id
               JOIN ops.evidence_occurrence o ON o.evidence_id = i.id
               WHERE i.origin = 'mail' AND o.provider_copy_id = 'last' AND o.revoked_at IS NULL"""
        ).fetchone()
        assert row is not None
        evidence_id, revision_id, span_id, key = row
        support = SupportRef(key, Citation(evidence_span_id=span_id))
        original = belief(conn, "before-withdrawal", (support,))

    fake_embeds(monkeypatch, {})
    handle_read_source({"payload": {"source_id": source_id}})
    with connect(dsn) as conn:
        assert conn.execute(
            "SELECT read_state, ingest_tier FROM cmap.source WHERE id = %s", (source_id,),
        ).fetchone() == ("read", "indexed_unextracted")
        assert conn.execute(
            "SELECT count(*) FROM cmap.chunk WHERE source_id = %s AND embedding IS NOT NULL",
            (source_id,),
        ).fetchone() == (1,)

    queue = Queue(dsn)
    payload = {"evidence_id": evidence_id, "revision_id": revision_id}
    job_id = queue.enqueue("thread", "observations", "a" * 64, payload)
    lease = queue.claim()
    assert lease is not None and lease.id == job_id
    provider_calls = []

    def dispatch(job: JobLease, seat: str, request: UUID, maximum: Decimal) -> PaidResult[SupportRef]:
        provider_calls.append(request)
        # Commit withdrawal on another connection while the provider request is in flight.
        with connect(dsn) as conn:
            assert remove_occurrence(
                conn, "fixture", "mailbox", "last",
                reason="folder_removal", evidence={"folder": folder},
            ) == "last_copy_retracted"
        return PaidResult(support, ModelProvenance(seat, "fixture"), maximum)

    def apply(conn: Connection[TupleRow], output: SupportRef) -> None:
        belief(conn, "in-flight-output", (output,))

    def run(job: JobLease) -> bool:
        return queue.run_paid(
            job, seats=("fixture",), ceiling_usd=Decimal(1),
            max_cost_usd=lambda _: Decimal("0.01"), dispatch=dispatch,
            recover=lambda *_: None, apply=apply,
        )

    assert not run(lease)
    assert queue.enqueue("thread", "observations", "b" * 64, payload) is not None
    stale = queue.claim()
    assert stale is not None
    with pytest.raises(RightsWithdrawn):
        run(stale)
    assert len(provider_calls) == 1

    with connect(dsn) as conn:
        assert conn.execute(
            """SELECT retracted_at IS NOT NULL, suppress_recollect, withdrawal_reason
               FROM cmap.intake_item WHERE id = %s""", (item_id,),
        ).fetchone() == (True, True, "last_copy")
        assert conn.execute(
            "SELECT retracted_at IS NOT NULL FROM cmap.source WHERE id = %s", (source_id,),
        ).fetchone() == (True,)
        assert conn.execute(
            "SELECT count(*) FROM cmap.chunk WHERE source_id = %s AND embedding IS NOT NULL",
            (source_id,),
        ).fetchone() == (0,)
        assert conn.execute(
            "SELECT usable_for_reasoning FROM ops.evidence_access(%s, NULL)", (evidence_id,),
        ).fetchone() == (False,)
        assert conn.execute("SELECT id, status FROM ops.claim_version").fetchall() == [
            (original, "blocked"),
        ]
        assert conn.execute("SELECT count(*) FROM ops.job_completion_receipt").fetchone() == (0,)
