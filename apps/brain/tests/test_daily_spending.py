"""#520, Q202: at the daily limit old reading waits, and the owner is told why."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from brain import ai_cost, daily_spending
from brain.config import Settings
from brain.db import INTAKE_BACKFILL_LANE, INTERVIEW_LANE, insert_job
from brain.intake.ingest import ingest_thread
from brain.worker import claim_next_job

NEW_YORK = ZoneInfo("America/New_York")


@pytest.fixture()
def day(db: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """A day at $80 of a limit of $75, with no message really sent."""
    sent: list[str] = []
    state: dict[str, Any] = {"spent": 80.0, "sent": sent, "refuse": False}

    def send(text: str, _settings: Any) -> None:
        if state["refuse"]:
            raise RuntimeError("Teams proactive route returned HTTP 503")
        sent.append(text)

    db.execute("DELETE FROM cmap.spending_report")
    db.execute("DELETE FROM cmap.ai_cost_daily")
    db.execute("DELETE FROM cmap.intake_item")
    db.commit()
    monkeypatch.setattr(
        daily_spending, "get_settings", lambda: Settings(brain_old_work_daily_limit_usd=75)
    )
    monkeypatch.setattr(ai_cost, "all_ai_today", lambda: state["spent"])
    monkeypatch.setattr(ai_cost, "allowed_today", lambda: ai_cost._read_spending((0, 0, 0))[2])
    monkeypatch.setattr(daily_spending.route_guard, "send_to_owner", send)
    daily_spending._readings.clear()
    daily_spending._warned.clear()
    yield state
    db.rollback()
    db.execute("DELETE FROM cmap.spending_report")
    db.execute("DELETE FROM cmap.ai_cost_daily")
    db.execute("DELETE FROM cmap.intake_item")
    db.commit()


def _job(db: Any, name: str, *, arrived: int, written: int | None, kind: str = "classify_extract") -> str:
    """One reading job of a conversation that arrived and was last written days ago."""
    source = db.execute(
        "INSERT INTO cmap.source (kind, title, sha256, storage_path, bytes, origin, external_ref, created_at, "
        "effective_date) VALUES ('transcript', %s, %s, 'x', 1, 'email', %s, "
        "now() - make_interval(days => %s), '2019-01-01') RETURNING id::text",
        (name, name, name, arrived),
    ).fetchone()[0]
    if written is not None:
        for number, age in enumerate((written + 400, written)):
            db.execute(
                "INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at, body_text, "
                "raw, content_hash) VALUES ('email', %s, %s, now() - make_interval(days => %s), 't', "
                "'{}', %s)",
                (f"{name}{number}", name, age, f"{name}{number}"),
            )
    job = db.execute(
        "INSERT INTO cmap.job (kind, payload, created_at) VALUES (%s, "
        "jsonb_build_object('source_id', %s::text), now() - make_interval(days => %s)) "
        "RETURNING id::text",
        (kind, source, arrived),
    ).fetchone()[0]
    db.commit()
    return str(job)


def _due(db: Any) -> set[str]:
    rows = db.execute(
        "SELECT id::text FROM cmap.job WHERE state = 'queued' AND run_after <= now()"
    ).fetchall()
    db.commit()
    return {row[0] for row in rows}


@pytest.mark.parametrize("kind", daily_spending.READING_KINDS)
def test_at_the_limit_old_reading_waits_and_new_reading_goes_on(
    db: Any, day: dict[str, Any], kind: str
) -> None:
    old = _job(db, "old", arrived=5, written=5, kind=kind)
    imported = _job(db, "imported", arrived=0, written=900, kind=kind)
    backfill = _job(db, "backfill", arrived=5, written=5, kind=kind)
    interview = _job(db, "interview", arrived=5, written=None, kind=kind)
    for job, lane in ((backfill, INTAKE_BACKFILL_LANE), (interview, INTERVIEW_LANE)):
        db.execute("UPDATE cmap.job SET lane = %s WHERE id = %s", (lane, job))
    # Began in 2019; somebody answered in it today.
    answered = _job(db, "answered", arrived=0, written=0, kind=kind)
    upload = _job(db, "upload", arrived=0, written=None, kind=kind)
    daily_spending.check_daily_spending()
    assert _due(db) == {answered, upload, interview}
    claimed = claim_next_job(kinds=(kind,))
    assert claimed is not None and str(claimed["id"]) in {answered, upload}, "not behind the old ones"
    until = db.execute(
        "SELECT DISTINCT run_after FROM cmap.job WHERE id = ANY(%s::uuid[])", ([old, imported, backfill],)
    ).fetchall()
    db.commit()
    tomorrow = datetime.now(NEW_YORK).date() + timedelta(days=1)
    assert [row[0].astimezone(NEW_YORK) for row in until] == [
        datetime.combine(tomorrow, datetime.min.time(), NEW_YORK)
    ]


def test_an_administrator_lets_the_day_go_on(
    db: Any, day: dict[str, Any], client: TestClient, admin_headers: dict[str, str],
    user_headers: dict[str, str],
) -> None:
    url = "/sources/spending/go-on"
    assert client.post(url, headers=admin_headers, json={}).status_code == 409, "not reached yet"
    old = _job(db, "old", arrived=5, written=5)
    daily_spending.check_daily_spending()
    assert _due(db) == set()
    assert client.post(url, headers=user_headers, json={}).status_code == 403
    assert client.post(url, headers=admin_headers, json={"usd": 90}).status_code == 200
    daily_spending.check_daily_spending()
    assert _due(db) == {old}
    day["spent"] = 90.0  # the higher amount is a limit too
    daily_spending.check_daily_spending()
    assert _due(db) == set()
    body = client.post(url, headers=admin_headers, json={}).json()["spending_report"]
    assert body["allowed_usd"] is None and body["allowed_at"]
    day["spent"] = 5000.0
    daily_spending.check_daily_spending()
    assert _due(db) == {old}
    who = db.execute("SELECT allowed_by IS NOT NULL FROM cmap.spending_report").fetchone()
    assert who == (True,)
    assert client.get("/sources/health", headers=admin_headers).json()["spending_report"]["text"]


def test_below_the_limit_nothing_waits_and_nothing_is_reported(db: Any, day: dict[str, Any]) -> None:
    old = _job(db, "old", arrived=5, written=5)
    daily_spending.check_daily_spending()
    day["spent"] = 1.0  # the next day
    daily_spending.check_daily_spending()
    assert _due(db) == {old}
    marked = db.execute("SELECT count(*) FROM cmap.job WHERE payload ? 'spending_wait'").fetchone()
    assert marked == (0,)


def test_without_a_limit_nothing_happens(
    db: Any, day: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        daily_spending, "get_settings", lambda: Settings(brain_old_work_daily_limit_usd=None)
    )
    old = _job(db, "old", arrived=5, written=5)
    db.execute(
        "UPDATE cmap.job SET run_after = now() + interval '9 hours', payload = payload || "
        "jsonb_build_object('spending_wait', now() - interval '1 hour')"
    )
    db.commit()
    daily_spending.check_daily_spending()  # taken away while the job waited
    assert _due(db) == {old} and day["sent"] == []


def test_a_job_parked_for_another_reason_keeps_its_date(
    db: Any, day: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(daily_spending, "BATCH", 2)
    parked = _job(db, "parked", arrived=5, written=5)
    db.execute("UPDATE cmap.job SET run_after = '2099-01-01', payload = payload || '{\"held_by\": \"x\"}'")
    db.commit()
    old = {_job(db, f"old{n}", arrived=5, written=5) for n in range(5)}
    dates = "SELECT id::text, run_after FROM cmap.job ORDER BY id"
    before = db.execute(dates).fetchall()
    db.commit()
    daily_spending.check_daily_spending()
    assert _due(db) == set()
    day["spent"] = 1.0
    daily_spending.check_daily_spending()
    assert _due(db) == old and parked not in old
    assert db.execute(dates).fetchall() == before


def test_an_attachment_is_as_old_as_the_newest_mail_that_carries_it(
    db: Any, day: dict[str, Any]
) -> None:
    """Old mail imported today brings its files today."""
    jobs = {}
    for name, ages in (("old", (900,)), ("both", (900, 0)), ("unknown", ())):
        jobs[name] = _job(db, name, arrived=0, written=None, kind="read_source")
        db.execute(
            "UPDATE cmap.source SET provider_item_type = 'attachment' WHERE title = %s", (name,)
        )
        for age in ages:
            mail = f"{name}-{age}"
            db.execute(
                "INSERT INTO cmap.intake_item (origin, external_id, thread_key, sent_at) "
                "VALUES ('email', %s, %s, now() - make_interval(days => %s))",
                (mail, mail, age),
            )
            db.execute(
                "INSERT INTO cmap.source_parent_link (source_id, origin, workspace_id, parent_type, "
                "parent_id, surface) SELECT id, 'email', 'w', 'message', %s, 'attachment' "
                "FROM cmap.source WHERE title = %s",
                (mail, name),
            )
    db.commit()
    daily_spending.check_daily_spending()
    assert _due(db) == {jobs["both"], jobs["unknown"]}


def test_a_new_message_in_a_waiting_conversation_is_read_at_once(
    db: Any, day: dict[str, Any], storage: Any
) -> None:
    now = datetime.now(NEW_YORK)
    db.execute("INSERT INTO cmap.intake_thread (origin, thread_key, verdict) VALUES ('clickup', 'T1', 'kept')")

    def arrive(number: int, sent: datetime) -> str:
        db.execute(
            "INSERT INTO cmap.intake_item (origin, external_id, thread_key, author_ref, sent_at, "
            "body_text) VALUES ('clickup', %s, 'T1', 'Synthetic', %s, %s)",
            (f"T1-{number}", sent, f"The order number {number} ships by sea."),
        )
        ingest_thread(db, "clickup", "T1", "Synthetic", now)
        source = db.execute(
            "SELECT source_id::text FROM cmap.intake_thread WHERE thread_key = 'T1'"
        ).fetchone()[0]
        job = insert_job(db, "read_source", {"source_id": source})
        db.commit()
        return job

    first = arrive(1, now - timedelta(days=9))
    daily_spending.check_daily_spending()
    assert _due(db) == set()
    second = arrive(2, now)
    daily_spending.check_daily_spending()
    assert _due(db) == {second} and first != second


def test_the_report_goes_once_and_is_tried_again_when_it_did_not_go(
    db: Any, day: dict[str, Any]
) -> None:
    day["refuse"] = True
    daily_spending.check_daily_spending()
    assert db.execute("SELECT sent_at, send_tries, send_error FROM cmap.spending_report").fetchone() == (
        None, 1, "RuntimeError: Teams proactive route returned HTTP 503"
    )
    db.commit()
    day["refuse"] = False
    for _ in range(3):
        daily_spending.check_daily_spending()
    assert len(day["sent"]) == 1
    assert "/map/sources" in day["sent"][0]


def test_the_report_names_the_cause(db: Any, day: dict[str, Any]) -> None:
    """A pile of old files, as on 2026-12-25: many more questions, each dearer."""
    now = datetime(2026, 12, 25, 6, 0, tzinfo=NEW_YORK)
    for days, stage, calls, usd in (
        (0, "flat", 100_000, 100.0), (0, "resolve_match", 20_000, 8.0),
        *((back, "flat", 8_000, 5.0) for back in (1, 2, 3)),
        *((back, "resolve", 60_000, 25.0) for back in (1, 2, 3)),
    ):
        db.execute(
            "INSERT INTO cmap.ai_cost_daily (day, stage, model, provider, calls, usd) "
            "VALUES (%s, %s, 'm', 'p', %s, %s)",
            (now.date() - timedelta(days=days), stage, calls, usd),
        )
    source = db.execute(
        "INSERT INTO cmap.source (kind, title, sha256, storage_path, bytes, original_filename, created_at) "
        "VALUES ('xlsx', 'A person''s name', 'big', 'x', 1, 'A person''s name.xlsx', "
        "'2026-12-22 12:00-05') "
        "RETURNING id::text"
    ).fetchone()[0]
    db.execute(
        "INSERT INTO cmap.job (kind, state, payload, created_at, finished_at) VALUES "
        "('classify_extract', 'done', jsonb_build_object('source_id', %s::text, 'usage', "
        "jsonb_build_object('frontier_calls', 5000)), '2026-12-24 12:00-05', '2026-12-25 02:00-05')",
        (source,),
    )
    db.execute(
        "INSERT INTO cmap.job (kind, state, run_after) VALUES "
        "('classify_extract', 'queued', '2026-12-26 00:00-05'), "
        "('decisions', 'queued', '2027-01-31 00:00-05')"
    )
    db.commit()
    text = daily_spending.write_report(now, 108.0, 75.0, last_hour=12.0)
    assert text.startswith(
        "Oracle has spent $108 on AI today by 6:00 AM EST; a usual whole day costs $30. "
        "The main reason is reading files and messages. Your daily limit is $75."
    )
    assert "Reading files and messages: $100, usually $5.00; 12 times as many questions" in text
    assert "Matching and describing names: $8.00" in text and "other work" not in text.lower()
    assert "each question cost 1.6 times as much" in text
    assert "One spreadsheet (it arrived December 22, number " in text
    assert "caused 100% of the reading and fact questions" in text
    assert "Failures are not the cause: 0 of 1 jobs failed" in text
    assert "1 files or conversations, about $100" in text
    assert "finding decisions" not in text.lower(), "held on purpose until another day"
    assert "one more hour at the present pace costs about $12" in text.lower()
    assert "person" not in text


@pytest.mark.parametrize("kind", daily_spending.READING_KINDS)
def test_claim_between_sweeps_skips_only_old_reading(
    db: Any, day: dict[str, Any], kind: str
) -> None:
    daily_spending.check_daily_spending()
    old = _job(db, "late import", arrived=5, written=5, kind=kind)
    fresh = _job(db, "fresh", arrived=0, written=0, kind=kind)
    claimed = claim_next_job(kinds=(kind,))
    assert claimed is not None and str(claimed["id"]) == fresh
    assert claim_next_job(kinds=(kind,)) is None
    assert _due(db) == {old}
    day["spent"] = 1.0
    claimed = claim_next_job(kinds=(kind,))
    assert claimed is not None and str(claimed["id"]) == old


@pytest.mark.parametrize("unknown", [True, False])
def test_recommendation_requires_a_complete_estimate(
    monkeypatch: pytest.MonkeyPatch, unknown: bool
) -> None:
    pool = MagicMock()
    conn = pool.connection.return_value.__enter__.return_value
    monkeypatch.setattr(daily_spending, "get_pool", lambda: pool)
    today = {"finding facts": (5.0, 10.0)}
    monkeypatch.setattr(daily_spending, "_work_of_day", lambda *_: (today, {}, None))
    monkeypatch.setattr(daily_spending, "_finished_jobs", lambda *_: ([], False))
    monkeypatch.setattr(daily_spending, "_one_file", lambda *_: [])
    queued = [("relations", 2)]
    if unknown:
        queued.append(("classify_extract", 5000))
    conn.execute.return_value.fetchall.side_effect = [[("relations", 10)], [], queued]
    text = daily_spending.write_report(datetime.now(NEW_YORK), 80, 75, last_hour=2)
    assert "2 files or conversations, about $1.00" in text
    assert ("Recommendation: let it go on today" in text) is not unknown
    assert ("total cost of waiting work is unknown" in text) is unknown


def test_claim_filter_respects_the_daily_allowance_and_interviews(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        daily_spending, "get_settings", lambda: Settings(brain_old_work_daily_limit_usd=75)
    )
    monkeypatch.setattr(ai_cost, "all_ai_today", lambda: 80)
    monkeypatch.setattr(ai_cost, "allowed_today", lambda: 90)
    assert daily_spending.reading_claim_filter(INTAKE_BACKFILL_LANE) == ("", ())
    monkeypatch.setattr(ai_cost, "all_ai_today", lambda: 90)
    assert daily_spending.reading_claim_filter(INTERVIEW_LANE) == ("", ())
    clause, params = daily_spending.reading_claim_filter(INTAKE_BACKFILL_LANE)
    assert clause and params == (list(daily_spending.READING_KINDS), 2)
