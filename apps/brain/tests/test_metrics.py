"""#520 J1: operational numbers are counted or uploaded, never invented."""

from __future__ import annotations

import ast
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from flow_seed import source

from brain import metrics
from brain.extract.events import upsert_event

BRAIN = Path(metrics.__file__).parent
NOW = datetime(2026, 12, 24, tzinfo=UTC)


def _line(db: Any, src: tuple[str, str], key: str, entered: datetime, days: int | None) -> None:
    times = [("Sales order line entered", entered)]
    if days is not None:
        times.append(("Shipped to customer", entered + timedelta(days=days)))
    for activity, when in times:
        upsert_event(
            db, origin="order_history", scope="pop-erp", external_event_key=f"{key}:{activity}",
            activity=activity, occurred_at=when, source_id=src[0], chunk_id=src[1],
            quote="order", objects=[("order_line", key, "subject")],
        )


def _source(db: Any) -> tuple[str, str]:
    source_id = source(db, "Orders")
    chunk = db.execute(
        "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
        "VALUES (%s, 0, '{}'::jsonb, 'order lines', 5) RETURNING id::text", (source_id,)
    ).fetchone()[0]
    return str(source_id), chunk


def _upload(client: TestClient, headers: dict[str, str], csv: str, **kw: str) -> Any:
    body = {
        "key": "approval_days", "name": "Licensor approval time", "unit": "days",
        "definition": "Median days from submission to the licensor's approval.",
        "source_system": "DesignFlow PLM export", "function_key": "licensing",
        "period_column": "Month", "value_column": "Days", "csv": csv, **kw,
    }
    return client.post("/metrics/upload", headers=headers, json=body)


def test_months_without_enough_history_are_not_published(db: Any) -> None:
    src = _source(db)
    start = datetime(2025, 12, 3, tzinfo=UTC)
    _line(db, src, "first", start, None)
    for n in range(25):
        # Soon after history starts only fast orders can be seen.
        _line(db, src, f"early{n}", datetime(2026, 1, 5, tzinfo=UTC), 5)
        _line(db, src, f"june{n}", datetime(2026, 3, 1, tzinfo=UTC), 100 + n % 3)
        _line(db, src, f"now{n}", datetime(2026, 11, 1, tzinfo=UTC), 40)
        _line(db, src, f"backwards{n}", datetime(2026, 7, 20, tzinfo=UTC), -10)
    for n in range(19):
        _line(db, src, f"few{n}", datetime(2026, 7, 1, tzinfo=UTC), 60)
    db.commit()
    assert metrics.refresh_order_to_invoice(NOW) == {"months": 1, "lines": 25}
    metrics.refresh_order_to_invoice(NOW)
    (metric,) = metrics.load_metrics(db)
    assert metric["values"] == [
        {"period": "2026-06", "value": 101, "sample_size": 25, "dims": {}}
    ]
    # Withdrawn order records leave the number.
    db.execute("UPDATE cmap.process_event SET retracted_at = now()")
    db.commit()
    metrics.refresh_order_to_invoice(NOW)
    assert metrics.load_metrics(db) == []


def test_upload_maps_to_metric(
    db: Any, client: TestClient, admin_headers: dict[str, str], user_headers: dict[str, str]
) -> None:
    db.execute(
        "INSERT INTO cmap.function (key, name) VALUES ('licensing', 'Licensing') "
        "ON CONFLICT (key) DO NOTHING"
    )
    db.commit()
    csv = "Month,Days,Note\n2026-10,12.5,\n2026-11,\"1,014\",late\n"
    assert _upload(client, user_headers, csv).status_code == 403
    assert _upload(client, admin_headers, csv).json() == {"key": "approval_days", "months": 2}
    assert _upload(client, admin_headers, "Month,Days\n2026-11,14\n").status_code == 200
    (metric,) = client.get("/metrics", headers=user_headers).json()["metrics"]
    assert metric["function"] == "Licensing"
    assert [(v["period"], v["value"]) for v in metric["values"]] == [
        ("2026-10", 12.5), ("2026-11", 14)
    ]


def test_bad_rows_rejected_with_report(
    db: Any, client: TestClient, admin_headers: dict[str, str]
) -> None:
    bad = "Month,Days\n2026-10,12\n2026-10,13\n2026-13,4\n2026-11,about 9\n2026-12,nan\n"
    reply = _upload(client, admin_headers, bad, function_key="")
    assert reply.status_code == 422
    assert reply.json()["detail"].split("\n") == [
        "row 3: month 2026-10 appears twice",
        "row 4: '2026-13' is not a month (use 2026-11)",
        "row 5: 'about 9' is not a number",
        "row 6: 'nan' is not a number",
    ]
    reply = _upload(client, admin_headers, "Mon,Days\n2026-10,1\n", function_key="")
    assert reply.json()["detail"] == "the file has no column named 'Month'"
    counted = _upload(
        client, admin_headers, "Month,Days\n2026-10,1\n", key="order_to_invoice_days",
        function_key="",
    )
    assert counted.status_code == 422
    assert db.execute("SELECT count(*) FROM cmap.metric_def").fetchone()[0] == 0


def test_ambiguous_files_and_changed_meaning_are_refused(
    db: Any, client: TestClient, admin_headers: dict[str, str]
) -> None:
    def refused(csv: str, **kw: str) -> str:
        reply = _upload(client, admin_headers, csv, function_key="", **kw)
        assert reply.status_code == 422, reply.text
        return str(reply.json()["detail"])

    # Without quotes, 1,014 is two values and must not be stored as 1.
    assert "row 2: more values than columns" in refused("Month,Days\n2026-10,1,014\n")
    assert "two columns named 'Days'" in refused("Month,Days,Days\n2026-10,1,2\n")
    assert "'2026-02-31' is not a month" in refused("Month,Days\n2026-02-31,1\n")
    good = "Month,Days\n2026-10-31,12\n"
    assert _upload(client, admin_headers, good, function_key="").status_code == 200
    assert "another unit: 'days'" in refused(good, unit="weeks")
    assert "another definition" in refused(good, definition="Average days, artwork only, by month.")
    assert "another source system" in refused(good, source_system="Somebody's own list")
    unit, value = db.execute(
        "SELECT d.unit, v.value FROM cmap.metric_def d JOIN cmap.metric_value v "
        "ON v.metric_id = d.id"
    ).fetchone()
    assert (unit, value) == ("days", 12)


def test_no_write_path_exists() -> None:
    """The feed and its API write only to the brain's own two metric tables."""
    written: set[str] = set()
    for path in (BRAIN / "metrics.py", BRAIN / "api" / "metrics.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                written |= set(
                    re.findall(r"(?:INSERT INTO|DELETE FROM|^UPDATE|TRUNCATE) ([\w.]+)", node.value)
                )
    assert written == {"cmap.metric_def", "cmap.metric_value"}
