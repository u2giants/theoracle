"""DesignFlow PLM projections, including exact item and dated MG identifiers."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime

from psycopg import Connection
from psycopg.rows import TupleRow

from ops.spine import (
    Identifier,
    MasterRecord,
    source_rows,
    sync_identifiers,
    sync_nodes,
)

ITEM_SKU = "designflow.sku"


@dataclass(frozen=True)
class DesignFlowIdentifier:
    kind: str
    source_id: str
    namespace: str
    code: str
    valid_from: datetime | None = None
    valid_to: datetime | None = None


def sync_designflow(
    conn: Connection[TupleRow],
    rows: Iterable[MasterRecord] | Callable[[], Iterable[MasterRecord]],
    identifiers: Iterable[DesignFlowIdentifier] | Callable[[], Iterable[DesignFlowIdentifier]] = (),
) -> dict[tuple[str, str], int]:
    """Load master records and source-scoped SKU/MG codes in the same transaction."""
    with conn.transaction():
        nodes = sync_nodes(conn, "designflow", source_rows(rows))
        sync_identifiers(conn, (
            Identifier(row.namespace, row.code, nodes[row.kind, row.source_id],
                       row.valid_from, row.valid_to)
            for row in source_rows(identifiers)
        ))
    return nodes
