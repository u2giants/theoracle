"""Record operational beliefs with separate valid and knowledge time."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from psycopg import Connection
from psycopg.rows import TupleRow, class_row
from psycopg.types.json import Jsonb

from ops.graph_store import Derivation, SupportRef, lock_graph_writes, record_derivation
from ops.privacy import Json
from ops.revocation import invalidate_derivations


@dataclass(frozen=True)
class SupportSet:
    label: str
    members: tuple[SupportRef, ...]


@dataclass(frozen=True)
class BeliefVersion:
    id: int
    statement: str
    condition_json: dict[str, Json]
    valid_from: datetime
    valid_to: datetime | None
    known_from: datetime
    known_to: datetime | None
    replaces_claim_version_id: int | None
    correction_reason: str | None
    corrected_by_employee_id: UUID | None


def _write_support_sets(
    conn: Connection[TupleRow], version_id: int, support_sets: Sequence[SupportSet]
) -> None:
    seen: set[frozenset[SupportRef]] = set()
    for support in support_sets:
        members = frozenset(support.members)
        if not members:
            raise ValueError("a support set requires at least one witness")
        if members in seen:
            continue
        seen.add(members)
        row = conn.execute(
            """INSERT INTO ops.support_set (claim_version_id, set_label, witness_count)
               VALUES (%s, %s, %s) RETURNING id""",
            (version_id, support.label, len({member.independence_key for member in members})),
        ).fetchone()
        assert row is not None
        with conn.cursor() as cur:
            cur.executemany(
                """INSERT INTO ops.support_set_member (support_set_id, independence_key,
                       evidence_span_id, sheet_row_id, event_id) VALUES (%s, %s, %s, %s, %s)""",
                [(row[0], *member.values()) for member in dict.fromkeys(support.members)],
            )


def record_claim_version(
    conn: Connection[TupleRow],
    claim_key: str,
    *,
    claim_kind: str,
    statement: str,
    valid_from: datetime,
    support_sets: Sequence[SupportSet],
    valid_to: datetime | None = None,
    known_from: datetime | None = None,
    known_to: datetime | None = None,
    subject_node_id: int | None = None,
    condition_json: Mapping[str, Json] | None = None,
    derivation: Derivation | None = None,
) -> int:
    """Record one version. The caller supplies bounds when importing historical versions."""
    if not support_sets:
        raise ValueError("a recorded belief requires a support set")
    with conn.transaction():
        lock_graph_writes(conn)
        conn.execute(
            """INSERT INTO ops.claim (claim_key, claim_kind, subject_node_id)
               VALUES (%s, %s, %s) ON CONFLICT (claim_key) DO NOTHING""",
            (claim_key, claim_kind, subject_node_id),
        )
        claim = conn.execute(
            "SELECT id, claim_kind, subject_node_id FROM ops.claim WHERE claim_key = %s",
            (claim_key,),
        ).fetchone()
        assert claim is not None
        if claim[1] != claim_kind or (subject_node_id is not None and claim[2] != subject_node_id):
            raise ValueError("claim key already belongs to a different kind or subject")
        version = conn.execute(
            """INSERT INTO ops.claim_version (claim_id, statement, condition_json, status,
                   valid_from, valid_to, known_from, known_to)
               VALUES (%s, %s, %s, %s, %s, %s, coalesce(%s, clock_timestamp()), %s)
               RETURNING id""",
            (claim[0], statement, Jsonb(dict(condition_json or {})),
             "current" if known_to is None else "superseded",
             valid_from, valid_to, known_from, known_to),
        ).fetchone()
        assert version is not None
        version_id = int(version[0])
        _write_support_sets(conn, version_id, support_sets)
        if derivation is not None:
            record_derivation(conn, derivation, claim_version_id=version_id)
        return version_id


def query_beliefs_as_of(
    conn: Connection[TupleRow],
    claim_key: str,
    *,
    valid_at: datetime,
    known_at: datetime,
) -> list[BeliefVersion]:
    """Trusted ledger read with half-open intervals and immediate withdrawal filtering."""
    with conn.cursor(row_factory=class_row(BeliefVersion)) as cur:
        return cur.execute(
            """SELECT v.id, v.statement, v.condition_json, v.valid_from, v.valid_to,
                      v.known_from, v.known_to, v.replaces_claim_version_id,
                      v.correction_reason, v.corrected_by_employee_id
               FROM ops.claim c JOIN ops.claim_version v ON v.claim_id = c.id
               WHERE c.claim_key = %s AND v.status <> 'blocked'
                 AND tstzrange(v.valid_from, v.valid_to, '[)') @> %s::timestamptz
                 AND tstzrange(v.known_from, v.known_to, '[)') @> %s::timestamptz
                 AND (EXISTS (
                     SELECT FROM ops.support_set s WHERE s.claim_version_id = v.id
                     AND s.status = 'active' AND ops.live_support_set(s.id)
                 ) OR v.correction_reason IS NOT NULL AND NOT EXISTS (
                     SELECT FROM ops.support_set s WHERE s.claim_version_id = v.id
                 ))
               ORDER BY v.known_from, v.id""",
            (claim_key, valid_at, known_at),
        ).fetchall()


def correct_claim_version(
    conn: Connection[TupleRow],
    claim_version_id: int,
    *,
    new_statement: str,
    reason: str,
    employee_id: UUID,
    condition_json: Mapping[str, Json] | None = None,
    support_sets: Sequence[SupportSet] = (),
) -> int:
    """The explanation and employee identify a human correction as its own authority."""
    reason = reason.strip()
    if not reason or not new_statement.strip():
        raise ValueError("a correction requires a statement and reason")
    with conn.transaction():
        lock_graph_writes(conn)
        previous = conn.execute(
            """UPDATE ops.claim_version
               SET known_to = clock_timestamp(), status = 'superseded'
               WHERE id = %s AND status = 'current' AND known_to IS NULL
               RETURNING claim_id, valid_from, valid_to, known_to, condition_json""",
            (claim_version_id,),
        ).fetchone()
        if previous is None:
            raise ValueError("correction requires the current claim version")
        claim_id, valid_from, valid_to, boundary, previous_conditions = previous
        corrected = conn.execute(
            """INSERT INTO ops.claim_version (claim_id, statement, condition_json,
                   valid_from, valid_to, known_from, replaces_claim_version_id,
                   correction_reason, corrected_by_employee_id)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
            (claim_id, new_statement,
             Jsonb(previous_conditions if condition_json is None else dict(condition_json)),
             valid_from, valid_to, boundary, claim_version_id, reason, employee_id),
        ).fetchone()
        assert corrected is not None
        replacement_id = int(corrected[0])
        _write_support_sets(conn, replacement_id, support_sets)
        invalidate_derivations(
            conn, claim_ids=[claim_version_id], edge_ids=[], superseded_at=boundary,
        )
        return replacement_id
