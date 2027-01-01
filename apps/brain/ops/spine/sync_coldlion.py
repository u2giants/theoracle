"""ColdLion ERP projections, with channel-specific customer accounts."""

from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace

from psycopg import Connection
from psycopg.rows import TupleRow

from ops.spine import MasterRecord, source_rows, sync_nodes

CHANNELS = ("store", "website", "marketplace")


def _project(rows: Iterable[MasterRecord]) -> Iterator[MasterRecord]:
    for row in rows:
        if row.kind == "customer_account":
            channel = row.attributes.get("channel")
            if channel not in CHANNELS:
                raise ValueError("ColdLion customer account requires an explicit channel")
            yield replace(row, source_id=f"{channel}:{row.source_id}")
        elif row.kind == "licensor" and row.source_id == "VM":
            yield replace(row, display_name="Paramount")
        else:
            yield row


def sync_coldlion(
    conn: Connection[TupleRow],
    rows: Iterable[MasterRecord] | Callable[[], Iterable[MasterRecord]],
) -> dict[tuple[str, str], int]:
    """Load ERP records without collapsing customer accounts across channels."""
    return sync_nodes(conn, "coldlion", _project(source_rows(rows)))
