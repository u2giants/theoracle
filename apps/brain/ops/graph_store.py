"""Write typed operational edges and their citations in one transaction."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from psycopg import Connection
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from ops.privacy import Json


@dataclass(frozen=True)
class Citation:
    evidence_span_id: int | None = None
    sheet_row_id: int | None = None
    event_id: int | None = None


@dataclass(frozen=True)
class SupportRef:
    independence_key: str
    citation: Citation

    def values(self) -> tuple[str, int | None, int | None, int | None]:
        return (
            self.independence_key,
            self.citation.evidence_span_id,
            self.citation.sheet_row_id,
            self.citation.event_id,
        )


@dataclass(frozen=True)
class Derivation:
    kind: str
    evidence_item_ids: tuple[int, ...] = ()
    claim_version_ids: tuple[int, ...] = ()
    model_seat: str | None = None
    host: str | None = None
    prompt_hash: str | None = None


def lock_graph_writes(conn: Connection[TupleRow]) -> None:
    """Serialize ledger mutations, including revocations of alternate support sets."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('ops.graph_writes'))")


def record_derivation(
    conn: Connection[TupleRow],
    derivation: Derivation,
    *,
    claim_version_id: int | None = None,
    edge_id: int | None = None,
) -> None:
    """Record lineage within the transaction that creates its newly allocated target."""
    if derivation.claim_version_ids:
        live = conn.execute(
            """SELECT count(*) FROM ops.claim_version
               WHERE id = ANY(%s) AND status = 'current' AND known_to IS NULL
                 AND (%s::bigint IS NULL OR id < %s)""",
            (list(derivation.claim_version_ids), claim_version_id, claim_version_id),
        ).fetchone()
        if live != (len(set(derivation.claim_version_ids)),):
            raise ValueError("derivation requires earlier, current input claims")
    if derivation.evidence_item_ids:
        live = conn.execute(
            """SELECT count(*) FROM ops.evidence_item
               WHERE id = ANY(%s) AND retracted_at IS NULL
                 AND erased_at IS NULL AND NOT quarantined""",
            (list(derivation.evidence_item_ids),),
        ).fetchone()
        if live != (len(set(derivation.evidence_item_ids)),):
            raise ValueError("derivation requires available input evidence")
    row = conn.execute(
        """INSERT INTO ops.derivation_run (derivation_kind, target_claim_version_id,
               target_edge_id, model_seat, host, prompt_hash)
           VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
        (derivation.kind, claim_version_id, edge_id,
         derivation.model_seat, derivation.host, derivation.prompt_hash),
    ).fetchone()
    assert row is not None
    conn.execute(
        """INSERT INTO ops.derivation_input (derivation_run_id, evidence_item_id)
           SELECT %s, unnest(%s::bigint[]) ON CONFLICT DO NOTHING""",
        (row[0], list(derivation.evidence_item_ids)),
    )
    conn.execute(
        """INSERT INTO ops.derivation_claim_input (derivation_run_id, claim_version_id)
           SELECT %s, unnest(%s::bigint[]) ON CONFLICT DO NOTHING""",
        (row[0], list(derivation.claim_version_ids)),
    )


def record_edge(
    conn: Connection[TupleRow],
    from_node_id: int,
    rel_type: str,
    to_node_id: int,
    *,
    supports: Sequence[SupportRef],
    valid_from: datetime | None = None,
    valid_to: datetime | None = None,
    recorded_at: datetime | None = None,
    stance: str = "practice",
    condition_json: Mapping[str, Json] | None = None,
    slack_days: Decimal | int | float | None = None,
    deadline_known: bool = False,
    derivation: Derivation | None = None,
) -> int:
    if not supports:
        raise ValueError("an edge needs at least one citation")
    slack = None if slack_days is None else Decimal(str(slack_days))
    if deadline_known and slack is None:
        raise ValueError("a known deadline requires slack_days")
    if slack is not None and not slack.is_finite():
        raise ValueError("slack_days must be finite")
    with conn.transaction():
        lock_graph_writes(conn)
        allowed = conn.execute(
            """SELECT 1 FROM ops.node src, ops.node dst, ops.edge_ontology o
               WHERE src.id = %s AND dst.id = %s
                 AND (o.from_kind, o.rel_type, o.to_kind) = (src.kind, %s, dst.kind)""",
            (from_node_id, to_node_id, rel_type),
        ).fetchone()
        if allowed is None:
            raise ValueError("disallowed edge ontology triple")
        row = conn.execute(
            """INSERT INTO ops.edge (from_node_id, rel_type, to_node_id, valid_from, valid_to,
                   recorded_at, stance, condition_json, slack_days, deadline_known)
               VALUES (%s, %s, %s, coalesce(%s, '-infinity'::timestamptz), %s,
                       coalesce(%s, clock_timestamp()), %s, %s, %s, %s) RETURNING id""",
            (from_node_id, rel_type, to_node_id, valid_from, valid_to, recorded_at,
             stance, Jsonb(dict(condition_json or {})), slack, deadline_known),
        ).fetchone()
        assert row is not None
        edge_id = int(row[0])
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO ops.edge_support (edge_id, independence_key, evidence_span_id,
                       sheet_row_id, event_id) VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT DO NOTHING""",
                [(edge_id, *ref.values()) for ref in dict.fromkeys(supports)],
            )
        if derivation is not None:
            record_derivation(conn, derivation, edge_id=edge_id)
    return edge_id


def support_employee(employee_id: UUID | None) -> UUID:
    if employee_id is None:
        raise ValueError("graph reads require an authenticated employee")
    return employee_id
