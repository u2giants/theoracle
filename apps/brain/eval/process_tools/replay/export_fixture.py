"""Build the synthetic replay fixture and export it as OCEL 2.0 JSON.

Run in the brain environment against a disposable database:
  DATABASE_URL=... uv run python eval/process_tools/replay/export_fixture.py OUT.json
Synthetic data only: split deliveries, two orders sharing a customer PO and
SKU, a rework (second invoice), tied dates and one incomplete order.
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime, timedelta

import psycopg

from brain.config import get_settings
from brain.extract.events import export_ocel, upsert_event

T0 = datetime(2026, 1, 5, tzinfo=UTC)


def build(conn: psycopg.Connection) -> None:
    for i in range(6):
        key = f"F-{i}"
        title = f"Sales order {key}"
        source = conn.execute(
            "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes) "
            "VALUES ('text', %s, %s, %s, %s) RETURNING id",
            (title, f"test/{key}", key, len(title)),
        ).fetchone()
        assert source is not None
        chunk = conn.execute(
            "INSERT INTO cmap.chunk (source_id, ordinal, locator, text, token_count) "
            "VALUES (%s, 0, '{}', %s, 1) RETURNING id",
            (source[0], title),
        ).fetchone()
        assert chunk is not None

        for line in (1, 2):
            entered_at = T0 + timedelta(days=i)
            milestones = [("Sales order line entered", entered_at)]
            if line == 1 and i != 5:
                milestones.extend([
                    ("PO sent to factory", datetime(2026, 2, 1, tzinfo=UTC)),
                    ("Left factory port (ETD)", datetime(2026, 2, 20, tzinfo=UTC)),
                ])
            if line == 1 and i != 4:
                milestones.append(("Invoiced", datetime(2026, 3, 1, tzinfo=UTC) + timedelta(days=i)))
            if line == 1 and i == 2:
                milestones.append(("Invoiced", datetime(2026, 3, 9, tzinfo=UTC)))
            if line == 2 and i == 3:
                milestones.append(("Invoiced", datetime(2026, 2, 1, tzinfo=UTC)))
            for j, (activity, at) in enumerate(milestones):
                upsert_event(
                    conn, origin="order_history", scope="order_history",
                    external_event_key=f"{key}#{line}:{j}", activity=activity,
                    occurred_at=at, source_id=str(source[0]), chunk_id=str(chunk[0]), quote=title,
                    objects=[
                        ("order", key, "subject"), ("order_line", f"{key}#{line}", "subject"),
                        ("sku", f"S{line}", "requested"), ("customer", "C1", "customer"),
                    ],
                )
    conn.commit()


def main() -> None:
    with psycopg.connect(get_settings().database_url) as conn:
        conn.execute("TRUNCATE cmap.source CASCADE")
        conn.execute("TRUNCATE cmap.process_object CASCADE")
        build(conn)
        doc = export_ocel(conn)
    with open(sys.argv[1], "w") as fh:
        json.dump(doc, fh, sort_keys=True)


if __name__ == "__main__":
    main()
