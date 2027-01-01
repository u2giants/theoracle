"""ClickUp task identities from an approved structured projection."""

from collections.abc import Callable, Iterable

from psycopg import Connection
from psycopg.rows import TupleRow

from ops.spine import MasterRecord, source_rows, sync_nodes


def sync_clickup(
    conn: Connection[TupleRow],
    rows: Iterable[MasterRecord] | Callable[[], Iterable[MasterRecord]],
) -> dict[tuple[str, str], int]:
    """Load task IDs without copying private task titles or free text."""
    tasks = (MasterRecord("clickup_task", row.source_id, row.source_id) for row in source_rows(rows))
    return sync_nodes(conn, "clickup", tasks)
