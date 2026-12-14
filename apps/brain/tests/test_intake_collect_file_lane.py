"""Check the lane written by delta collection without external services."""

import json
import sqlite3
from contextlib import closing, nullcontext
from unittest.mock import Mock

from psycopg.types.json import Json

from brain.config import Settings
from brain.intake import collect


def test_delta_stores_message_files_job_in_backfill_lane(monkeypatch):
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("ATTACH DATABASE ':memory:' AS cmap")
        db.execute(
            "CREATE TABLE cmap.job (id INTEGER PRIMARY KEY, kind TEXT, payload TEXT, "
            "lane TEXT DEFAULT 'main', state TEXT DEFAULT 'queued')"
        )

        def execute(query, params=()):
            values = tuple(
                json.dumps(param.obj) if isinstance(param, Json) else param
                for param in params
            )
            return db.execute(query.replace("%s", "?"), values)

        conn = Mock(execute=execute, commit=db.commit)
        pool = Mock(connection=lambda: nullcontext(conn))
        monkeypatch.setattr(collect, "get_pool", lambda settings: pool)
        monkeypatch.setattr(collect, "seed_roster_if_empty", lambda conn, settings: None)
        monkeypatch.setattr(collect, "_roster", lambda conn, employee_id: [])
        monkeypatch.setattr(collect, "_states", lambda conn: {})

        report = collect.run_collect(Settings(brain_intake_enabled=True))

        assert report["files_queued"]
        jobs = db.execute("SELECT kind, payload->>'mode', lane FROM cmap.job").fetchall()
        assert jobs == [("intake_collect", "message_files", "intake_backfill")]
