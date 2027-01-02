"""Fold held evidence chronologically and independently verify decisions to act."""

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Literal

from psycopg import Connection
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from ops.extract_observations import ObservationKind, split_clauses

State = Literal["open_in_held_evidence", "answered", "superseded", "unclear"]
RoleFit = Literal["match", "mismatch", "unclear"]
PROMPT_PATH = Path(__file__).with_name("prompts") / "obligation_blind_verify.md"


@dataclass(frozen=True)
class Observation:
    id: int
    span_id: int
    conversation_key: str
    said_at: datetime
    kind: ObservationKind
    request_key: str | None = None
    target_request_key: str = "unclear"
    asker_node_id: int | None = None
    asked_node_id: int | None = None
    expected_role_node_id: int | None = None
    assigned_role_ids: tuple[int, ...] = ()
    due_at: datetime | None = None
    subjects: frozenset[int] = frozenset()
    candidate_nodes: frozenset[int] = frozenset()
    contested: bool = False
    supersedes: bool = False


@dataclass(frozen=True)
class RecordedEvent:
    id: int
    occurred_at: datetime
    kind: str
    subjects: frozenset[int]


@dataclass(frozen=True)
class Obligation:
    request_key: str
    opening: Observation
    role_fit: RoleFit
    due_at: datetime | None
    waiting_on_node_id: int | None
    state: State = "open_in_held_evidence"
    closed_by_observation_id: int | None = None
    contested_by: Observation | None = None
    subjects: frozenset[int] = frozenset()
    candidate_link_count: int = 0
    blind_verified: bool = False


@dataclass(frozen=True, order=True)
class TimelineEntry:
    at: datetime
    source: Literal["observation", "event"]
    id: int
    kind: str


@dataclass(frozen=True)
class WorkCase:
    subject_node_id: int
    timeline: tuple[TimelineEntry, ...]
    open_obligation_count: int
    excluded_candidate_count: int


@dataclass(frozen=True)
class FoldResult:
    obligations: dict[str, Obligation]
    work_cases: dict[int, WorkCase]
    excluded_candidate_count: int


def _role_fit(observation: Observation) -> RoleFit:
    if observation.expected_role_node_id is None or not observation.assigned_role_ids:
        return "unclear"
    return "match" if observation.expected_role_node_id in observation.assigned_role_ids else "mismatch"


def _applies(obligation: Obligation, observation: Observation) -> bool:
    opening = obligation.opening
    shared_subject = bool(opening.subjects & observation.subjects)
    if opening.conversation_key != observation.conversation_key:
        return shared_subject
    # A local reply may omit the code. An explicit conflicting code bars the link.
    return shared_subject or not opening.subjects or not observation.subjects


def fold(
    observations: Iterable[Observation],
    events: Iterable[RecordedEvent] = (),
    *,
    verified_closures: frozenset[int] = frozenset(),
) -> FoldResult:
    """Use original speech time and stable IDs, independent of read order."""
    obligations: dict[str, Obligation] = {}
    timelines: dict[int, list[TimelineEntry]] = defaultdict(list)
    excluded_by_subject: dict[int, int] = defaultdict(int)
    excluded_total = 0
    for observation in sorted(observations, key=lambda row: (row.said_at, row.span_id, row.id)):
        for subject in observation.subjects:
            timelines[subject].append(TimelineEntry(
                observation.said_at, "observation", observation.id, observation.kind
            ))
        for candidate in observation.candidate_nodes:
            excluded_by_subject[candidate] += 1
        excluded_total += len(observation.candidate_nodes)

        if observation.kind == "request_opened" and observation.request_key is not None:
            obligations[observation.request_key] = Obligation(
                observation.request_key, observation, _role_fit(observation),
                observation.due_at, observation.asked_node_id, subjects=observation.subjects,
                candidate_link_count=len(observation.candidate_nodes),
            )
            continue
        key = observation.target_request_key
        prior = obligations.get(key)
        if prior is None or not _applies(prior, observation):
            continue
        # A target link does not transfer a different clause's identifiers to the request.
        prior = replace(prior, candidate_link_count=(
            prior.candidate_link_count + len(observation.candidate_nodes)
        ))
        if prior.state in ("answered", "superseded"):
            obligations[key] = prior
            continue
        if observation.kind == "promise_made" and observation.due_at is not None:
            prior = replace(prior, due_at=observation.due_at)
        closing_state: State | None = None
        if observation.kind == "request_answered":
            closing_state = "answered"
        elif observation.kind == "change_requested" and observation.supersedes:
            closing_state = "superseded"
        if closing_state is not None:
            # A later claimed answer cannot clear an earlier dispute on its own.
            disputed = observation.contested or prior.contested_by is not None
            if disputed and observation.id not in verified_closures:
                prior = replace(prior, state="unclear", contested_by=observation)
            else:
                prior = replace(
                    prior, state=closing_state, closed_by_observation_id=observation.id,
                    waiting_on_node_id=None, contested_by=None,
                    blind_verified=observation.id in verified_closures,
                )
        obligations[key] = prior

    for event in events:
        for subject in event.subjects:
            timelines[subject].append(TimelineEntry(event.occurred_at, "event", event.id, event.kind))
    open_counts: dict[int, int] = defaultdict(int)
    for obligation in obligations.values():
        if obligation.state == "open_in_held_evidence":
            for subject in obligation.subjects:
                open_counts[subject] += 1
    cases = {
        subject: WorkCase(subject, tuple(sorted(timeline)), open_counts[subject],
                          excluded_by_subject[subject])
        for subject, timeline in sorted(timelines.items())
    }
    return FoldResult(obligations, cases, excluded_total)


def _observations(conn: Connection[TupleRow], cutoff_at: datetime | None) -> list[Observation]:
    return [
        Observation(
            id=row[0], span_id=row[1], conversation_key=row[2], said_at=row[3], kind=row[4],
            request_key=row[5], target_request_key=row[6], asker_node_id=row[7],
            asked_node_id=row[8], expected_role_node_id=row[9], due_at=row[10],
            contested=row[11], supersedes=row[12], assigned_role_ids=tuple(row[13]),
            subjects=frozenset(row[14]), candidate_nodes=frozenset(row[15]),
        )
        for row in conn.execute(
            """
            SELECT o.id, o.evidence_span_id, o.conversation_key, o.said_at, o.kind, o.request_key,
                   o.target_request_key, o.asker_node_id, o.asked_node_id, o.expected_role_node_id,
                   o.promised_due_at, o.condition_json->>'contested' = 'true',
                   o.condition_json->>'supersedes' = 'true',
                   ARRAY(SELECT a.role_node_id FROM ops.role_assignment a
                         WHERE a.person_node_id = o.asked_node_id AND a.valid_from <= o.said_at
                           AND (a.valid_to IS NULL OR o.said_at < a.valid_to)
                         ORDER BY a.role_node_id),
                   ARRAY(SELECT s.node_id FROM ops.observation_subject s WHERE s.observation_id = o.id),
                   ARRAY(SELECT c.candidate_node_id FROM ops.link_candidate c
                         WHERE c.observation_id = o.id AND c.status IN ('candidate', 'undecided'))
            FROM ops.readable_observation o
            WHERE (%s::timestamptz IS NULL OR o.said_at <= %s)
            """,
            (cutoff_at, cutoff_at),
        )
    ]


def _events(conn: Connection[TupleRow]) -> Iterable[RecordedEvent]:
    for event_id, occurred_at, kind, nodes in conn.execute(
        """
        SELECT e.id, e.occurred_at, e.activity, array_agg(DISTINCT s.node_id)
        FROM ops.event e JOIN ops.event_subject s ON s.event_id = e.id
        WHERE e.basis = 'recorded' AND e.record_ref_json IS NOT NULL AND e.occurred_at IS NOT NULL
          AND (e.evidence_span_id IS NULL OR EXISTS (
              SELECT 1 FROM ops.readable_obligation_span span WHERE span.id = e.evidence_span_id
          ))
        GROUP BY e.id
        """
    ):
        yield RecordedEvent(event_id, occurred_at, kind, frozenset(nodes))


def _lock_snapshots(conn: Connection[TupleRow]) -> None:
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('ops.obligation_snapshots'))")


def _lock_rights(conn: Connection[TupleRow]) -> None:
    conn.execute("SELECT rights_version FROM ops.privacy_state WHERE singleton FOR SHARE")


def _write_snapshots(conn: Connection[TupleRow], result: FoldResult) -> None:
    conn.execute("DELETE FROM ops.obligation_state WHERE NOT (request_key = ANY(%s))",
                 (list(result.obligations),))
    conn.execute("DELETE FROM ops.work_case WHERE NOT (subject_node_id = ANY(%s))",
                 (list(result.work_cases),))
    with conn.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO ops.obligation_state (
                request_key, conversation_key, opening_observation_id, asker_node_id,
                asked_node_id, owner_role_node_id, role_fit, opened_at, due_at,
                waiting_on_node_id, state, closed_by_observation_id, confirmed_subject_node_ids,
                candidate_link_count, blind_verified
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (request_key) DO UPDATE SET
                conversation_key = EXCLUDED.conversation_key,
                opening_observation_id = EXCLUDED.opening_observation_id,
                asker_node_id = EXCLUDED.asker_node_id, asked_node_id = EXCLUDED.asked_node_id,
                owner_role_node_id = EXCLUDED.owner_role_node_id, role_fit = EXCLUDED.role_fit,
                opened_at = EXCLUDED.opened_at, due_at = EXCLUDED.due_at,
                waiting_on_node_id = EXCLUDED.waiting_on_node_id, state = EXCLUDED.state,
                closed_by_observation_id = EXCLUDED.closed_by_observation_id,
                confirmed_subject_node_ids = EXCLUDED.confirmed_subject_node_ids,
                candidate_link_count = EXCLUDED.candidate_link_count,
                blind_verified = EXCLUDED.blind_verified, alert_suppressed_reason = NULL,
                updated_at = now()
            """,
            [
                (
                    key, o.opening.conversation_key, o.opening.id, o.opening.asker_node_id,
                    o.opening.asked_node_id, o.opening.expected_role_node_id, o.role_fit,
                    o.opening.said_at, o.due_at, o.waiting_on_node_id, o.state,
                    o.closed_by_observation_id, sorted(o.subjects), o.candidate_link_count,
                    o.blind_verified,
                )
                for key, o in result.obligations.items()
            ],
        )
        cursor.executemany(
            """
            INSERT INTO ops.work_case (
                subject_node_id, timeline_json, open_obligation_count, excluded_candidate_count
            ) VALUES (%s, %s, %s, %s)
            ON CONFLICT (subject_node_id) DO UPDATE SET
                timeline_json = EXCLUDED.timeline_json,
                open_obligation_count = EXCLUDED.open_obligation_count,
                excluded_candidate_count = EXCLUDED.excluded_candidate_count,
                rebuilt_at = now()
            """,
            [
                (
                    node,
                    Jsonb([{"at": entry.at.isoformat(), "source": entry.source, "id": entry.id,
                            "kind": entry.kind} for entry in case.timeline]),
                    case.open_obligation_count, case.excluded_candidate_count,
                )
                for node, case in result.work_cases.items()
            ],
        )


@dataclass(frozen=True)
class BlindSpan:
    span_id: int
    text: str = field(repr=False)
    said_at: datetime
    said_by: str | None = field(repr=False)
    conversation_key: str


@dataclass(frozen=True)
class BlindInput:
    original_words: str = field(repr=False)
    opening_span_id: int
    spans: tuple[BlindSpan, ...]
    cutoff_at: datetime


@dataclass(frozen=True)
class BlindDecision:
    verdict: Literal["still_waiting", "answered", "superseded", "unclear"]
    supporting_span_ids: tuple[int, ...] = ()


Verifier = Callable[[str, BlindInput], BlindDecision]


@dataclass(frozen=True)
class Verification:
    alert_allowed: bool = False
    blind_verified: bool = False
    alert_suppressed_reason: str | None = None


def _coverage_complete(
    conn: Connection[TupleRow], scopes: list[TupleRow], opened_at: datetime, cutoff_at: datetime
) -> bool:
    if not scopes or cutoff_at <= opened_at:
        return False
    for connector, scope_key in scopes:
        covered_until = opened_at
        for start, end, held, upstream in conn.execute(
            """
            SELECT window_start, window_end, held_count, upstream_count
            FROM ops.coverage_window
            WHERE connector = %s AND scope_key = %s AND window_end > %s AND window_start < %s
            ORDER BY window_start, window_end
            """,
            (connector, scope_key, opened_at, cutoff_at),
        ):
            if upstream is None or held < upstream or start > covered_until:
                return False
            covered_until = max(end, covered_until)
        if covered_until < cutoff_at:
            return False
    return True


def _blind_input(
    conn: Connection[TupleRow], obligation: Obligation, cutoff_at: datetime
) -> BlindInput | None:
    opening = obligation.opening
    scopes = conn.execute(
        """
        WITH related_evidence AS (
            SELECT i.id FROM ops.evidence_item i
            WHERE coalesce(i.conversation_key, 'evidence:' || i.id) = %s
            UNION
            SELECT o.evidence_id FROM ops.observation o
            WHERE o.target_request_key = %s AND o.said_at BETWEEN %s AND %s
              AND EXISTS (SELECT 1 FROM ops.observation_subject s
                          WHERE s.observation_id = o.id AND s.node_id = ANY(%s))
        )
        SELECT DISTINCT e.origin, occurrence.mailbox_or_channel
        FROM related_evidence related JOIN ops.evidence_item e ON e.id = related.id
        JOIN ops.evidence_occurrence occurrence ON occurrence.evidence_id = e.id
        """,
        (opening.conversation_key, obligation.request_key,
         opening.said_at, cutoff_at, sorted(opening.subjects)),
    ).fetchall()
    if not _coverage_complete(conn, scopes, opening.said_at, cutoff_at):
        return None
    # A known turn missing screening, usable attribution, or the last held copy
    # is a gap even if the collector's last counts still agree.
    if conn.execute(
        """
        SELECT EXISTS (
            SELECT 1 FROM ops.evidence_item e
            JOIN LATERAL (
                SELECT r.id FROM ops.evidence_revision r
                WHERE r.evidence_id = e.id ORDER BY r.revision_no DESC LIMIT 1
            ) revision ON true
            WHERE (coalesce(e.conversation_key, 'evidence:' || e.id) = %s OR EXISTS (
                   SELECT 1 FROM ops.observation o JOIN ops.observation_subject subject
                     ON subject.observation_id = o.id
                   WHERE o.evidence_id = e.id AND o.target_request_key = %s
                     AND subject.node_id = ANY(%s)
                  ))
              AND (EXISTS (
                   SELECT 1 FROM ops.evidence_span s WHERE s.revision_id = revision.id
                     AND (s.said_at IS NULL OR s.said_at BETWEEN %s AND %s)
                     AND NOT EXISTS (
                         SELECT 1 FROM ops.readable_obligation_span held
                         WHERE held.id = s.id AND held.said_at IS NOT NULL
                     )
                  ) OR NOT EXISTS (
                   SELECT 1 FROM ops.evidence_span s WHERE s.revision_id = revision.id
                  ))
        )
        """,
        (opening.conversation_key, obligation.request_key, sorted(opening.subjects),
         opening.said_at, cutoff_at),
    ).fetchone() == (True,):
        return None

    # Match codes on the latest revision even before triage. Only the screened
    # view may supply text to the verifier. A missing match there is a gap.
    rows = conn.execute(
        """
        SELECT held.id, held.span_text, held.said_at, held.said_by,
               coalesce(e.conversation_key, 'evidence:' || e.id)
        FROM ops.evidence_span s JOIN ops.evidence_item e ON e.id = s.evidence_id
        LEFT JOIN ops.readable_obligation_span held ON held.id = s.id
        WHERE s.said_at BETWEEN %s AND %s AND s.revision_id = (
            SELECT r.id FROM ops.evidence_revision r WHERE r.evidence_id = e.id
            ORDER BY r.revision_no DESC LIMIT 1
        ) AND (
            coalesce(e.conversation_key, 'evidence:' || e.id) = %s OR (
                EXISTS (
                    SELECT 1 FROM ops.evidence_occurrence occurrence
                    JOIN unnest(%s::text[], %s::text[]) AS studied(connector, scope_key)
                      ON (studied.connector, studied.scope_key) =
                         (e.origin, occurrence.mailbox_or_channel)
                    WHERE occurrence.evidence_id = e.id
                      AND occurrence.usable AND occurrence.revoked_at IS NULL
                ) AND EXISTS (
                    SELECT 1
                    FROM regexp_matches(s.span_text, '[[:alnum:]_#]+(?:[./-][[:alnum:]_#]+)*', 'g')
                         AS code
                    JOIN ops.identifier ident ON ident.raw_code = code[1]
                    WHERE ident.node_id = ANY(%s)
                      AND ident.valid_from <= s.said_at
                      AND (ident.valid_to IS NULL OR s.said_at < ident.valid_to)
                      AND NOT EXISTS (
                          SELECT 1 FROM ops.identifier other WHERE other.raw_code = ident.raw_code
                            AND other.node_id <> ident.node_id AND other.valid_from <= s.said_at
                            AND (other.valid_to IS NULL OR s.said_at < other.valid_to)
                      )
                )
            )
        )
        ORDER BY s.said_at, s.id
        """,
        (opening.said_at, cutoff_at, opening.conversation_key, [scope[0] for scope in scopes],
         [scope[1] for scope in scopes], sorted(opening.subjects)),
    ).fetchall()
    if any(row[0] is None for row in rows):
        return None
    spans = tuple(BlindSpan(*row) for row in rows)
    source = conn.execute(
        """
        SELECT s.span_text, o.clause_index FROM ops.readable_observation o
        JOIN ops.readable_obligation_span s ON s.id = o.evidence_span_id WHERE o.id = %s
        """,
        (opening.id,),
    ).fetchone()
    if source is None:
        return None
    return BlindInput(split_clauses(source[0])[source[1]], opening.span_id, spans, cutoff_at)


def _blind_read(
    conn: Connection[TupleRow], obligation: Obligation, cutoff_at: datetime, verifier_fn: Verifier
) -> tuple[BlindInput | None, BlindDecision | None]:
    evidence = _blind_input(conn, obligation, cutoff_at)
    if evidence is None:
        return None, None
    decision = verifier_fn(PROMPT_PATH.read_text(encoding="utf-8"), evidence)
    return evidence, decision


def _supported_closure(decision: BlindDecision, evidence: BlindInput) -> bool:
    if decision.verdict not in ("answered", "superseded"):
        return False
    later_span_ids = {span.span_id for span in evidence.spans
                      if span.span_id != evidence.opening_span_id}
    return bool(decision.supporting_span_ids) and (
        set(decision.supporting_span_ids) <= later_span_ids
    )


def rebuild_obligations(
    conn: Connection[TupleRow], *, cutoff_at: datetime | None = None,
    verifier_fn: Verifier | None = None,
) -> FoldResult:
    """Publish only a complete timeline. Earlier cutoffs are read-only replays."""
    if verifier_fn is not None and cutoff_at is None:
        raise ValueError("contested verification requires an evidence cutoff")
    with conn.transaction():
        _lock_snapshots(conn)
        observations = _observations(conn, cutoff_at)
        pending = fold(observations)
        proofs: list[tuple[Obligation, BlindInput]] = []
        if verifier_fn is not None and cutoff_at is not None:
            for obligation in pending.obligations.values():
                contested = obligation.contested_by
                if contested is None:
                    continue
                evidence, decision = _blind_read(conn, obligation, cutoff_at, verifier_fn)
                expected = "answered" if contested.kind == "request_answered" else "superseded"
                if (evidence is not None and decision is not None and decision.verdict == expected
                        and _supported_closure(decision, evidence)
                        and contested.span_id in decision.supporting_span_ids):
                    proofs.append((obligation, evidence))

        _lock_rights(conn)
        observations = _observations(conn, None)
        events = list(_events(conn))
        historical = False
        if cutoff_at is not None:
            historical = any(o.said_at > cutoff_at for o in observations) or any(
                event.occurred_at > cutoff_at for event in events
            )
            observations = [o for o in observations if o.said_at <= cutoff_at]
            events = [event for event in events if event.occurred_at <= cutoff_at]
        current = fold(observations)
        verified: set[int] = set()
        for prior, evidence in proofs:
            if (prior.contested_by is not None and current.obligations.get(prior.request_key) == prior
                    and _blind_input(conn, prior, evidence.cutoff_at) == evidence):
                verified.add(prior.contested_by.id)
        result = fold(observations, events, verified_closures=frozenset(verified))
        if not historical:
            _write_snapshots(conn, result)
        return result


def deliver_once(
    conn: Connection[TupleRow], alert_key: str, send: Callable[[], None],
    *, authorized: Callable[[], bool] | None = None,
) -> str:
    """Commit the send reservation before calling an endpoint without idempotency.

    An ambiguous delivery is terminal. A replacement worker must never send it again.
    """
    with conn.transaction():
        conn.execute(
            """UPDATE ops.alert_outbox SET outcome = 'unknown', updated_at = clock_timestamp()
               WHERE outcome = 'dispatching' AND updated_at < clock_timestamp() - interval '2 minutes'"""
        )
        claimed = conn.execute(
            """INSERT INTO ops.alert_outbox (alert_key, outcome) VALUES (%s, 'dispatching')
               ON CONFLICT DO NOTHING RETURNING alert_key""", (alert_key,),
        ).fetchone()
    if claimed is None:
        return "duplicate"
    with conn.transaction():
        outcome = "suppressed"
        if authorized is None or authorized():
            try:
                send()
            except Exception:
                outcome = "unknown"
            else:
                outcome = "delivered"
        conn.execute(
            """UPDATE ops.alert_outbox SET outcome = %s, updated_at = clock_timestamp()
               WHERE alert_key = %s AND outcome = 'dispatching'""", (outcome, alert_key),
        )
    return outcome


def verify_before_alert(
    conn: Connection[TupleRow], request_key: str, *, cutoff_at: datetime, verifier_fn: Verifier
) -> Verification:
    """Revalidate a potential overdue alert against coverage and blind evidence."""
    with conn.transaction():
        _lock_snapshots(conn)
        obligation = fold(_observations(conn, cutoff_at)).obligations.get(request_key)
        evidence = decision = None
        if obligation is not None and obligation.state == "open_in_held_evidence":
            if obligation.due_at is not None and obligation.due_at < cutoff_at:
                evidence, decision = _blind_read(conn, obligation, cutoff_at, verifier_fn)
        _lock_rights(conn)
        current = fold(_observations(conn, cutoff_at)).obligations.get(request_key)
        result = Verification(alert_suppressed_reason="not_open_and_overdue")
        if current != obligation:
            result = Verification(alert_suppressed_reason="evidence_changed")
        elif obligation is not None and obligation.state == "open_in_held_evidence" and (
            obligation.due_at is not None and obligation.due_at < cutoff_at
        ):
            if evidence is None or _blind_input(conn, obligation, cutoff_at) != evidence:
                result = Verification(alert_suppressed_reason="incomplete_coverage")
            elif decision is not None and decision.verdict == "still_waiting":
                result = Verification(alert_allowed=True, blind_verified=True)
            elif decision is not None and _supported_closure(decision, evidence):
                result = Verification(blind_verified=True, alert_suppressed_reason=(
                    "answer_found" if decision.verdict == "answered" else "supersession_found"
                ))
            else:
                result = Verification(alert_suppressed_reason="blind_read_unclear")
        conn.execute(
            """
            UPDATE ops.obligation_state SET blind_verified = %s, alert_suppressed_reason = %s
            WHERE request_key = %s AND state = 'open_in_held_evidence'
            """,
            (result.blind_verified, result.alert_suppressed_reason, request_key),
        )
        return result
