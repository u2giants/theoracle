"""Withdrawal removes sample readings that depended on the withdrawn source."""

from typing import Any

import pytest
from psycopg.types.json import Jsonb

from brain.intake.retract import retract_or_delete_source_data


@pytest.mark.parametrize("hard_delete", [False, True])
def test_withdrawal_purges_sample_readings(db: Any, hard_delete: bool) -> None:
    withdrawn, surviving = (
        str(db.execute(
            "INSERT INTO cmap.source (kind, title, storage_path, sha256, bytes) "
            "VALUES ('transcript', 'Fixture', %s, %s, 7) RETURNING id",
            (f"fixture/{marker}", marker * 64),
        ).fetchone()[0])
        for marker in ("a", "b")
    )
    readings = [
        ([withdrawn], {}),
        ([], {"source_id": withdrawn, "quote": "Fixture text"}),
        ([], {"proof": {"files_sent": {"source_id": withdrawn, "quote": "Fixture text"}}}),
        ([surviving], {"proof": {"files_sent": {"source_id": surviving}}}),
    ]
    for item, (sources, reading) in enumerate(readings, start=1):
        db.execute(
            """INSERT INTO cmap.sample_delay (
                   item_id, sku, licensor, approved_on, photos_on, step, read_hash, source_ids, reading
               ) VALUES (%s, 'Fixture SKU', 'Fixture licensor', DATE '2026-12-01',
                         DATE '2026-12-05', 'factory', 'fixture', %s::uuid[], %s)""",
            (item, sources, Jsonb(reading)),
        )

    retract_or_delete_source_data(db, [withdrawn], hard_delete=hard_delete)

    assert db.execute("SELECT item_id FROM cmap.sample_delay").fetchall() == [(4,)]
