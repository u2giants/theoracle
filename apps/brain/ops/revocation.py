"""Retract evidence and recompute the affected graph and belief availability."""

from dataclasses import dataclass
from datetime import datetime

from psycopg import Connection
from psycopg.rows import TupleRow

from ops.graph_store import lock_graph_writes
from ops.intake_adapter import revoke_occurrence


@dataclass(frozen=True)
class Revocation:
    item_retracted: bool
    blocked_claim_versions: tuple[int, ...] = ()
    blocked_edges: tuple[int, ...] = ()


def revoke_by_external_id(
    conn: Connection[TupleRow],
    origin: str,
    external_id: str,
    *,
    mailbox_or_channel: str | None = None,
    provider_copy_id: str | None = None,
) -> Revocation:
    """Find the committed identity after taking the same lock as the publisher."""
    with conn.transaction():
        lock_graph_writes(conn)
        row = conn.execute(
            "SELECT id FROM ops.evidence_item WHERE origin = %s AND external_id = %s",
            (origin, external_id),
        ).fetchone()
        if row is None:
            return Revocation(False)
        return revoke_evidence_item(
            conn, int(row[0]), mailbox_or_channel=mailbox_or_channel,
            provider_copy_id=provider_copy_id,
        )


def invalidate_derivations(
    conn: Connection[TupleRow],
    *,
    claim_ids: list[int],
    edge_ids: list[int],
    evidence_item_id: int | None = None,
    superseded_at: datetime | None = None,
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """Walk indexed claim inputs, then invalidate only the reached outputs and resolutions."""
    rows = conn.execute(
        """WITH RECURSIVE affected(run_id, claim_id, edge_id) AS (
               SELECT NULL::bigint, id, NULL::bigint FROM unnest(%s::bigint[]) AS input(id)
               UNION
               SELECT r.id, r.target_claim_version_id, r.target_edge_id
               FROM affected a
               JOIN ops.derivation_claim_input i ON i.claim_version_id = a.claim_id
               JOIN ops.derivation_run r ON r.id = i.derivation_run_id
               WHERE r.status <> 'blocked'
           )
           SELECT run_id, claim_id, edge_id FROM affected""",
        (claim_ids,),
    ).fetchall()
    all_claims = sorted({int(row[1]) for row in rows if row[1] is not None})
    all_edges = sorted(set(edge_ids) | {int(row[2]) for row in rows if row[2] is not None})
    run_ids = [int(row[0]) for row in rows if row[0] is not None]
    # A correction closes knowledge intervals. Withdrawal removes the affected
    # versions from every knowledge-time view because their evidence is gone.
    if superseded_at is not None:
        conn.execute(
            """UPDATE ops.claim_version SET
                   status = CASE WHEN known_from < %s THEN 'superseded' ELSE 'blocked' END,
                   known_to = CASE WHEN known_from < %s THEN %s END
               WHERE id = ANY(%s) AND status = 'current' AND known_to IS NULL""",
            (superseded_at, superseded_at, superseded_at, all_claims),
        )
        conn.execute(
            """UPDATE ops.edge SET
                   status = CASE WHEN recorded_at < %s THEN 'superseded' ELSE 'blocked' END,
                   known_to = CASE WHEN recorded_at < %s THEN %s END
               WHERE id = ANY(%s) AND status = 'current' AND known_to IS NULL""",
            (superseded_at, superseded_at, superseded_at, all_edges),
        )
    else:
        conn.execute(
            "UPDATE ops.claim_version SET status = 'blocked' WHERE id = ANY(%s) AND status <> 'blocked'",
            (all_claims,),
        )
        conn.execute(
            "UPDATE ops.edge SET status = 'blocked' WHERE id = ANY(%s) AND status <> 'blocked'",
            (all_edges,),
        )
    conn.execute(
        """UPDATE ops.open_question SET status = 'open', resolved_by_claim_version_id = NULL
           WHERE resolved_by_claim_version_id = ANY(%s) AND status = 'resolved'""",
        (all_claims,),
    )
    conn.execute(
        """WITH impacted AS (
               SELECT id FROM ops.derivation_run WHERE target_claim_version_id = ANY(%s)
               UNION SELECT id FROM ops.derivation_run WHERE target_edge_id = ANY(%s)
               UNION SELECT unnest(%s::bigint[])
               UNION SELECT derivation_run_id FROM ops.derivation_input WHERE evidence_item_id = %s
           )
           UPDATE ops.derivation_run r SET
               status = CASE WHEN NOT %s AND
                   (r.target_claim_version_id = ANY(%s) OR r.target_edge_id = ANY(%s))
                   THEN 'blocked' ELSE 'stale' END,
               updated_at = clock_timestamp()
           FROM impacted i WHERE r.id = i.id AND r.status <> 'blocked'""",
        (all_claims, all_edges, run_ids, evidence_item_id, superseded_at is not None,
         all_claims, all_edges),
    )
    return tuple(all_claims), tuple(all_edges)


def revoke_evidence_item(
    conn: Connection[TupleRow],
    evidence_item_id: int,
    *,
    mailbox_or_channel: str | None = None,
    provider_copy_id: str | None = None,
) -> Revocation:
    """Withdraw a single occurrence or the whole item, including all dependent state."""
    if (mailbox_or_channel is None) != (provider_copy_id is None):
        raise ValueError("both occurrence identifiers are required")
    with conn.transaction():
        lock_graph_writes(conn)
        item = conn.execute(
            "SELECT retracted_at FROM ops.evidence_item WHERE id = %s FOR UPDATE",
            (evidence_item_id,),
        ).fetchone()
        if item is None or item[0] is not None:
            return Revocation(False)
        if mailbox_or_channel is not None and provider_copy_id is not None:
            # Intake may have already withdrawn this exact copy.
            changed = revoke_occurrence(conn, evidence_item_id, mailbox_or_channel, provider_copy_id)
            if not changed and not conn.execute(
                """SELECT 1 FROM ops.evidence_occurrence WHERE evidence_id = %s
                   AND mailbox_or_channel = %s AND provider_copy_id = %s AND revoked_at IS NOT NULL""",
                (evidence_item_id, mailbox_or_channel, provider_copy_id),
            ).fetchone():
                return Revocation(False)
            if conn.execute(
                """SELECT 1 FROM ops.evidence_occurrence
                   WHERE evidence_id = %s AND usable AND revoked_at IS NULL LIMIT 1""",
                (evidence_item_id,),
            ).fetchone():
                return Revocation(False)
        else:
            conn.execute(
                """UPDATE ops.evidence_occurrence SET usable = false, revoked_at = now()
                   WHERE evidence_id = %s AND revoked_at IS NULL""",
                (evidence_item_id,),
            )
        conn.execute(
            "UPDATE ops.evidence_item SET retracted_at = clock_timestamp() WHERE id = %s",
            (evidence_item_id,),
        )
        sets = conn.execute(
            "SELECT DISTINCT support_set_id FROM ops.support_set_member WHERE evidence_item_id = %s",
            (evidence_item_id,),
        ).fetchall()
        edges = conn.execute(
            "SELECT DISTINCT edge_id FROM ops.edge_support WHERE evidence_item_id = %s",
            (evidence_item_id,),
        ).fetchall()
        versions, blocked_edges = _recheck_support(conn, sets, edges, evidence_item_id)
        return Revocation(True, versions, blocked_edges)


def withdraw_sheet_support(
    conn: Connection[TupleRow], workbook_item_id: int, *, refresh: bool,
) -> None:
    """Collect affected outputs before a refresh cascades away the citation links."""
    sets = conn.execute(
        """DELETE FROM ops.support_set_member m USING ops.sheet_row r
           WHERE m.sheet_row_id = r.id AND r.workbook_item_id = %s
           AND (%s OR r.row_status IN ('proposed', 'mismatch')) RETURNING m.support_set_id""",
        (workbook_item_id, refresh),
    ).fetchall()
    edges = conn.execute(
        """DELETE FROM ops.edge_support e USING ops.sheet_row r
           WHERE e.sheet_row_id = r.id AND r.workbook_item_id = %s
           AND (%s OR r.row_status IN ('proposed', 'mismatch')) RETURNING e.edge_id""",
        (workbook_item_id, refresh),
    ).fetchall()
    if sets or edges:
        _recheck_support(conn, sets, edges)


def _recheck_support(
    conn: Connection[TupleRow], sets: list[TupleRow], edges: list[TupleRow],
    evidence_item_id: int | None = None,
) -> tuple[tuple[int, ...], tuple[int, ...]]:
    # Multiple references for the same witness are alternatives within a set.
    claims = conn.execute(
        """UPDATE ops.support_set s SET status = 'revoked'
           WHERE s.id = ANY(%s) AND s.status = 'active' AND NOT ops.live_support_set(s.id)
           RETURNING s.claim_version_id""",
        ([row[0] for row in sets],),
    ).fetchall()
    lost_claims = conn.execute(
        """SELECT id FROM ops.claim_version v WHERE id = ANY(%s) AND status <> 'blocked'
           AND NOT EXISTS (
               SELECT FROM ops.support_set s WHERE s.claim_version_id = v.id
               AND s.status = 'active' AND ops.live_support_set(s.id)
           )""",
        ([row[0] for row in claims],),
    ).fetchall()
    lost_edges = conn.execute(
        """SELECT id FROM ops.edge e WHERE id = ANY(%s) AND status <> 'blocked'
           AND NOT EXISTS (
               SELECT FROM ops.edge_support other WHERE other.edge_id = e.id
                 AND (other.sheet_row_id IS NULL OR EXISTS (
                     SELECT FROM ops.sheet_row WHERE id = other.sheet_row_id
                       AND row_status NOT IN ('mismatch', 'proposed')
                 ))
                 AND ops.live_graph_source(other.evidence_item_id, other.evidence_span_id, other.event_id)
           )""",
        ([row[0] for row in edges],),
    ).fetchall()
    return invalidate_derivations(
        conn,
        claim_ids=[int(row[0]) for row in lost_claims],
        edge_ids=[int(row[0]) for row in lost_edges],
        evidence_item_id=evidence_item_id,
    )
