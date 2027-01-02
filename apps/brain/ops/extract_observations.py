"""Read screened clauses into append-only observations with exact master links."""

import hashlib
import re
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Literal

from psycopg import Connection
from psycopg.rows import TupleRow
from psycopg.types.json import Jsonb

from ops.privacy import Json
from ops.queue import enqueue_on_conn
from ops.triage import ModelProvenance

ObservationKind = Literal[
    "request_opened", "request_answered", "promise_made", "change_requested",
    "decision_made", "blocker_reported",
]
PROMPT_PATH = Path(__file__).with_name("prompts") / "observation_read.md"
_CLAUSE_BOUNDARY = re.compile(r"[\r\n;；]+|(?<=[.!?])\s+|(?<=[。！？])")
_CODE = re.compile(r"[\w#]+(?:[./-][\w#]+)*")


@dataclass(frozen=True)
class EvidenceTurn:
    span_id: int
    text: str = field(repr=False)
    said_at: datetime | None
    said_by: str | None
    conversation_key: str


@dataclass(frozen=True)
class OpenRequest:
    key: str
    span_id: int
    original_words: str = field(repr=False)
    conversation_key: str
    confirmed_nodes: frozenset[int]


@dataclass(frozen=True)
class DatedRole:
    person_node_id: int
    role_node_id: int
    role_name: str
    source_authority: str


@dataclass(frozen=True)
class Rule:
    scope_key: str
    source_ref: str | None
    payload: object


@dataclass(frozen=True)
class ReadInput:
    span: EvidenceTurn
    clauses: tuple[str, ...]
    thread_turns: tuple[EvidenceTurn, ...]
    open_requests: tuple[OpenRequest, ...]
    participants: tuple[tuple[int, str], ...]
    candidate_subjects: tuple[tuple[int, str, str], ...]
    participant_roles: tuple[DatedRole, ...]
    roles: tuple[tuple[int, str], ...]
    rules: tuple[Rule, ...]


@dataclass(frozen=True)
class SubjectCandidate:
    node_id: int
    confidence: float
    status: Literal["candidate", "undecided"] = "undecided"


@dataclass(frozen=True)
class ObservationDraft:
    clause_index: int
    kind: ObservationKind
    target_request_key: str = "unclear"
    asker_node_id: int | None = None
    asked_node_id: int | None = None
    expected_role_node_id: int | None = None
    why_job_needs_it: str | None = None
    promised_due_at: datetime | None = None
    contested: bool = False
    supersedes: bool = False
    candidates: tuple[SubjectCandidate, ...] = ()
    conditions: Mapping[str, Json] = field(default_factory=dict)


ObservationReader = Callable[[str, ReadInput], tuple[ObservationDraft, ...]]


def split_clauses(text: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in _CLAUSE_BOUNDARY.split(text) if part.strip())


def _identifier_matches(
    conn: Connection[TupleRow], clauses: tuple[str, ...], said_at: datetime
) -> dict[str, set[int]]:
    tokens = sorted({token for clause in clauses for token in _CODE.findall(clause)})
    matches: dict[str, set[int]] = defaultdict(set)
    for code, node_id in conn.execute(
        """
        SELECT raw_code, node_id FROM ops.identifier
        WHERE raw_code = ANY(%s) AND valid_from <= %s AND (valid_to IS NULL OR %s < valid_to)
        """,
        (tokens, said_at, said_at),
    ):
        matches[code].add(node_id)
    return matches


def _clause_links(
    clause: str, matches: dict[str, set[int]]
) -> tuple[dict[int, str], set[int]]:
    confirmed: dict[int, str] = {}
    ambiguous: set[int] = set()
    for token in _CODE.findall(clause):
        nodes = matches.get(token, set())
        if len(nodes) == 1:
            confirmed.setdefault(next(iter(nodes)), token)
        else:
            ambiguous.update(nodes)
    return confirmed, ambiguous - confirmed.keys()


def _focal_span(conn: Connection[TupleRow], span_id: int) -> TupleRow | None:
    return conn.execute(
        """
        SELECT s.evidence_id, s.revision_id, s.span_text, s.said_at, s.said_by,
               coalesce(e.conversation_key, 'evidence:' || e.id)
        FROM ops.readable_obligation_span s JOIN ops.evidence_item e ON e.id = s.evidence_id
        WHERE s.id = %s AND s.said_at IS NOT NULL
        """,
        (span_id,),
    ).fetchone()


def _open_requests(
    conn: Connection[TupleRow], turn: EvidenceTurn, confirmed_nodes: set[int]
) -> tuple[OpenRequest, ...]:
    rows = conn.execute(
        """
        SELECT o.request_key, s.id, s.span_text, o.clause_index, o.conversation_key,
               ARRAY(SELECT subject.node_id FROM ops.observation_subject subject
                     WHERE subject.observation_id = o.id)
        FROM ops.readable_observation o
        JOIN ops.readable_obligation_span s ON s.id = o.evidence_span_id
        LEFT JOIN ops.obligation_state state ON state.request_key = o.request_key
        LEFT JOIN ops.readable_observation closing ON closing.id = state.closed_by_observation_id
        WHERE o.kind = 'request_opened' AND (o.said_at, s.id) < (%s, %s)
          AND (closing.id IS NULL OR closing.said_at >= %s)
          AND (o.conversation_key = %s OR EXISTS (
              SELECT 1 FROM ops.observation_subject subject
              WHERE subject.observation_id = o.id AND subject.node_id = ANY(%s)
          ))
        ORDER BY o.said_at, o.id
        """,
        (turn.said_at, turn.span_id, turn.said_at, turn.conversation_key, sorted(confirmed_nodes)),
    )
    return tuple(
        OpenRequest(key, span_id, split_clauses(text)[index], conversation, frozenset(nodes))
        for key, span_id, text, index, conversation, nodes in rows
    )


def _reader_input(
    conn: Connection[TupleRow],
    turn: EvidenceTurn,
    clauses: tuple[str, ...],
    participants: tuple[int, ...],
    confirmed_nodes: set[int],
    candidate_node_ids: tuple[int, ...],
) -> ReadInput:
    thread = tuple(EvidenceTurn(*row) for row in conn.execute(
        """
        SELECT s.id, s.span_text, s.said_at, s.said_by, e.conversation_key
        FROM ops.readable_obligation_span s JOIN ops.evidence_item e ON e.id = s.evidence_id
        WHERE e.conversation_key = %s AND (s.said_at, s.id) < (%s, %s)
        ORDER BY s.said_at, s.id
        """,
        (turn.conversation_key, turn.said_at, turn.span_id),
    ))
    dated_roles = tuple(DatedRole(*row) for row in conn.execute(
        """
        SELECT a.person_node_id, a.role_node_id, n.display_name, a.source_authority
        FROM ops.role_assignment a JOIN ops.node n ON n.id = a.role_node_id
        WHERE a.person_node_id = ANY(%s) AND a.valid_from <= %s
          AND (a.valid_to IS NULL OR %s < a.valid_to)
        ORDER BY a.person_node_id, a.role_node_id, a.id
        """,
        (list(participants), turn.said_at, turn.said_at),
    ))
    roles = tuple((node_id, name) for node_id, name in conn.execute(
        "SELECT id, display_name FROM ops.node WHERE kind = 'role' ORDER BY id"
    ))
    rules = tuple(Rule(*row) for row in conn.execute(
        """
        SELECT scope_key, source_ref, rule_payload_json FROM ops.expectation_version
        WHERE (expectation_kind = 'standard_term' OR
               (expectation_kind = 'business_rule' AND rule_payload_json->>'status' = 'settled'))
          AND valid_from <= %s AND (valid_to IS NULL OR %s < valid_to)
        ORDER BY expectation_kind, scope_key
        """,
        (turn.said_at, turn.said_at),
    ))
    people = tuple((node_id, name) for node_id, name in conn.execute(
        "SELECT id, display_name FROM ops.node WHERE id = ANY(%s) "
        "AND kind IN ('employee', 'external_contact') ORDER BY id",
        (list(participants),),
    ))
    candidates = tuple((node_id, name, kind) for node_id, name, kind in conn.execute(
        "SELECT id, display_name, kind FROM ops.node WHERE id = ANY(%s) ORDER BY id",
        (list(candidate_node_ids),),
    ))
    return ReadInput(turn, clauses, thread, _open_requests(conn, turn, confirmed_nodes),
                     people, candidates, dated_roles, roles, rules)


def _persist(
    conn: Connection[TupleRow],
    draft: ObservationDraft,
    context: ReadInput,
    focal: TupleRow,
    confirmed: dict[int, str],
    ambiguous: set[int],
    provenance: tuple[str, str, str],
) -> int:
    turn = context.span
    evidence_id, revision_id = focal[:2]
    target_key = "unclear"
    if draft.kind != "request_opened" and any(
        request.key == draft.target_request_key
        and (request.conversation_key == turn.conversation_key or
             bool(request.confirmed_nodes & confirmed.keys()))
        for request in context.open_requests
    ):
        target_key = draft.target_request_key
    elif draft.kind == "request_answered" and any(
        draft.target_request_key == f"{prior.span_id}:{index}"
        for prior in context.thread_turns
        for index in range(len(split_clauses(prior.text)))
    ):
        # The earlier turn may have been screened but not extracted yet.
        # Only an actual opening can consume this key in the chronological fold.
        target_key = draft.target_request_key
    request_key = (
        f"{turn.span_id}:{draft.clause_index}" if draft.kind == "request_opened" else None
    )
    context_span_ids = sorted({span.span_id for span in context.thread_turns}
                              | {request.span_id for request in context.open_requests})
    participant_ids = {node for node, _ in context.participants}
    key = (turn.span_id, draft.clause_index, draft.kind, target_key)
    prior = conn.execute(
        """
        SELECT o.id, readable.id, o.target_request_key FROM ops.observation o
        LEFT JOIN ops.readable_observation readable ON readable.id = o.id
        WHERE (o.evidence_span_id, o.clause_index, o.kind) = (%s, %s, %s)
          AND (o.target_request_key = %s OR
               (o.kind = 'request_answered' AND o.target_request_key = 'unclear'))
        ORDER BY (o.target_request_key = %s) DESC, o.id DESC LIMIT 1
        """,
        (*key, target_key),
    ).fetchone()
    # A resolved answer replaces the tentative read in the timeline.
    if prior is not None and prior[1] is not None and prior[2] == target_key:
        return int(prior[0])
    inserted = conn.execute(
        """
        INSERT INTO ops.observation (
            evidence_span_id, clause_index, kind, target_request_key, evidence_id, revision_id,
            conversation_key, request_key, asker_node_id, asked_node_id, expected_role_node_id,
            why_job_needs_it, promised_due_at, said_at, condition_json, context_span_ids,
            model_seat, host, prompt_hash, previous_read_id
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT DO NOTHING
        RETURNING id
        """,
        (
            *key, evidence_id, revision_id, turn.conversation_key, request_key,
            draft.asker_node_id if draft.asker_node_id in participant_ids else None,
            draft.asked_node_id if draft.asked_node_id in participant_ids else None,
            draft.expected_role_node_id if any(
                node == draft.expected_role_node_id for node, _ in context.roles
            ) else None,
            draft.why_job_needs_it, draft.promised_due_at, turn.said_at,
            Jsonb({**draft.conditions, "contested": draft.contested, "supersedes": draft.supersedes}),
            context_span_ids, *provenance, prior[0] if prior else 0,
        ),
    ).fetchone()
    if inserted is None:
        original = conn.execute(
            """
            SELECT id FROM ops.readable_observation
            WHERE (evidence_span_id, clause_index, kind, target_request_key) = (%s, %s, %s, %s)
            """,
            key,
        ).fetchone()
        assert original is not None
        return int(original[0])

    observation_id = int(inserted[0])
    candidate_ids = {node for node, _, _ in context.candidate_subjects} | ambiguous
    candidates = {
        candidate.node_id: candidate for candidate in draft.candidates
        if candidate.node_id in candidate_ids
    }
    for node_id in ambiguous:
        candidates.setdefault(node_id, SubjectCandidate(node_id, 1 / (len(ambiguous) + 1)))
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO ops.observation_subject VALUES (%s, %s, %s)",
            [(observation_id, node, code) for node, code in sorted(confirmed.items())],
        )
        cursor.executemany(
            """
            INSERT INTO ops.link_candidate (observation_id, candidate_node_id, confidence, status)
            SELECT %s, id, %s, %s FROM ops.node WHERE id = %s
            """,
            [
                (observation_id, candidate.confidence, candidate.status, node)
                for node, candidate in sorted(candidates.items())
                if node not in confirmed and 0 <= candidate.confidence <= 1
                and candidate.status in ("candidate", "undecided")
            ],
        )
    if request_key is not None:
        # A reader with no request ID cannot guess which ask the reply answered.
        # Re-read only already processed, unresolved replies through the normal worker.
        for evidence, revision in conn.execute(
            """
            SELECT DISTINCT a.evidence_id, a.revision_id FROM ops.readable_observation a
            JOIN ops.evidence_item item ON item.id = a.evidence_id
            JOIN ops.job j ON j.work_piece_key = item.origin || ':' || item.id
              AND j.stage = 'observations' AND j.payload_json->>'mode' = 'live'
              AND j.payload_json->>'revision_id' = a.revision_id::text
            WHERE a.kind = 'request_answered' AND a.target_request_key = 'unclear'
              AND (a.said_at, a.evidence_span_id) > (%s, %s)
              AND (a.conversation_key = %s OR EXISTS (
                  SELECT FROM ops.observation_subject sub
                  WHERE sub.observation_id = a.id AND sub.node_id = ANY(%s)
              ))
              AND NOT EXISTS (
                  SELECT FROM ops.readable_observation linked
                  WHERE linked.evidence_span_id = a.evidence_span_id
                    AND linked.clause_index = a.clause_index AND linked.kind = a.kind
                    AND linked.target_request_key <> 'unclear'
              )
            """,
            (turn.said_at, turn.span_id, turn.conversation_key, sorted(confirmed)),
        ):
            enqueue_on_conn(
                conn, f"reply:{revision}", "observations",
                hashlib.sha256(f"{revision}:{observation_id}".encode()).hexdigest(),
                {"evidence_id": evidence, "revision_id": revision, "mode": "live"},
            )
    return observation_id


class ContextChanged(Exception):
    """The paid drafts no longer describe the screened input."""


def extract_observations(
    conn: Connection[TupleRow],
    span_id: int,
    *,
    model: ModelProvenance,
    reader_fn: ObservationReader,
    expected: ReadInput | None = None,
    participant_node_ids: tuple[int, ...] = (),
    candidate_node_ids: tuple[int, ...] = (),
) -> tuple[int, ...]:
    """Read one screened span using the caller's qualified POP Admin seat."""
    with conn.transaction():
        focal = _focal_span(conn, span_id)
        if focal is None:
            if expected is not None:
                raise ContextChanged
            return ()
        _, _, text, said_at, said_by, conversation = focal
        turn = EvidenceTurn(span_id, text, said_at, said_by, conversation)
        clauses = split_clauses(text)
        matches = _identifier_matches(conn, clauses, said_at)
        clause_links = [_clause_links(clause, matches) for clause in clauses]
        confirmed_nodes = {node for confirmed, _ in clause_links for node in confirmed}
        context = _reader_input(
            conn, turn, clauses, participant_node_ids, confirmed_nodes, candidate_node_ids
        )
        prompt = PROMPT_PATH.read_text(encoding="utf-8")
        if expected is not None and context != expected:
            raise ContextChanged
        drafts = reader_fn(prompt, context)
        conn.execute("SELECT rights_version FROM ops.privacy_state WHERE singleton FOR SHARE")
        if _focal_span(conn, span_id) != focal or _reader_input(
            conn, turn, clauses, participant_node_ids, confirmed_nodes, candidate_node_ids
        ) != context:
            if expected is not None:
                raise ContextChanged
            return ()
        provenance = model.model_seat, model.host, hashlib.sha256(prompt.encode()).hexdigest()
        return tuple(dict.fromkeys(
            _persist(conn, draft, context, focal, *clause_links[draft.clause_index], provenance)
            for draft in drafts if 0 <= draft.clause_index < len(clause_links)
        ))
