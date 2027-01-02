"""Route employee questions and record text-free query telemetry."""

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID, uuid4

from psycopg.errors import QueryCanceled
from pydantic import AwareDatetime, Field, model_validator

from ops.answer import retrieve
from ops.answer.rerank import Embedder, Purpose, Selector, select
from ops.answer.retrieve import Sentence
from ops.answer.verify import ContractModel, OpsID, Said, Verified
from ops.db import ledger_access
from ops.events_sync import APPROVAL_STAGES
from ops.privacy import (
    EvidenceWithheld,
    check_ops_evidence_access,
    current_ops_rights_version,
)

logger = logging.getLogger(__name__)
QUESTION_LIMIT = 2000
SEARCH_SECONDS = 7
FILE_PAGE_SIZE = 12

type Shape = Literal[
    "trace_work", "open_obligations", "stage_variance", "blast_radius",
    "owner_or_decider", "rule_vs_practice", "what_changed", "find_precedent",
]
type PublicAbstention = Literal["not_recorded", "not_collected_in_coverage", "search_timed_out"]
type Abstention = PublicAbstention | Literal["withheld_no_existence_leak"]


class AnswerRequest(ContractModel, str_strip_whitespace=True):
    question: Annotated[str, Field(min_length=1, max_length=QUESTION_LIMIT)]
    shape: Shape | None = None
    code: Annotated[str, Field(min_length=1, max_length=160)] | None = None
    slip_days: Annotated[float, Field(gt=0, le=3650)] | None = None
    valid_as_of: AwareDatetime | None = None
    known_as_of: AwareDatetime | None = None
    file_id: OpsID | None = None
    after_span_id: OpsID | None = None

    @model_validator(mode="after")
    def require_file_for_continuation(self) -> "AnswerRequest":
        if any(value is not None and int(value) >= 2**63 for value in (self.file_id, self.after_span_id)):
            raise ValueError("file and span IDs must fit in a bigint")
        if self.after_span_id is not None and self.file_id is None:
            raise ValueError("after_span_id requires file_id")
        return self


class FileContinuation(ContractModel):
    file_id: OpsID
    after_span_id: OpsID


class AnswerResponse(ContractModel):
    shape: Shape
    sentences: list[Sentence]
    abstention: PublicAbstention | None
    message: str | None
    continuation: FileContinuation | None = None


@dataclass(frozen=True)
class Seat:
    name: str
    embed: Embedder | None = None
    rerank: Selector | None = None
    synthesize: Selector | None = None
    ready: Callable[[], bool] | None = None

    def __post_init__(self) -> None:
        if re.fullmatch(r"[a-z][a-z0-9_]{0,63}", self.name) is None:
            raise ValueError("a configured seat name is required")


_PATTERNS: tuple[tuple[Shape, str], ...] = (
    ("blast_radius", r"blast radius|what breaks|what .*delay|downstream|影响"),
    ("open_obligations", r"overdue|stuck|waiting on|open obligations|逾期|待办"),
    ("stage_variance", r"variance|overrun|actual.*budget|past budget|planned vs actual|against budget"
                       r"|losing.*days|exceeding.*budget|turnaround|median actual|超期|预算|偏差|对比"),
    ("owner_or_decider", r"who .*\b(?:owns|decides|approve|responsible)|谁.*(?:批准|负责)"),
    ("rule_vs_practice", r"rule|policy|sop|practice|规则|规定"),
    ("what_changed", r"what changed|changes? since|有什么变化|变更"),
    ("trace_work", r"trace|timeline|follow the work|where is|进度|跟踪|追踪"),
)


def classify(question: str) -> Shape:
    for shape, pattern in _PATTERNS:
        if re.search(pattern, question, re.IGNORECASE):
            return shape
    return "find_precedent"


_STAGES = (*APPROVAL_STAGES, "Group of Samples", "Sample", "3D sampling")
_STAGE_PATTERN = re.compile(
    r"(?<!\w)(?:" + "|".join(map(re.escape, sorted(_STAGES, key=len, reverse=True))) + r")(?!\w)",
    re.I,
)


def _structured(
    conn: retrieve.DB, employee: UUID | None, request: AnswerRequest, shape: Shape, nodes: tuple[int, ...],
) -> list[Verified]:
    if shape in ("trace_work", "what_changed"):
        return retrieve.timeline(conn, employee, nodes, recent=shape == "what_changed")
    if shape in ("open_obligations", "owner_or_decider"):
        return retrieve.obligations(conn, employee, nodes)
    if shape == "stage_variance":
        # Consume each whole stage once so pre-production does not also match production.
        mentions = {m[0].casefold() for m in _STAGE_PATTERN.finditer(request.question)}
        matched = [name for name in _STAGES if name.casefold() in mentions]
        if len(matched) <= 1:
            return [row.verified for row in retrieve.stage_findings(
                conn, employee, "stage_overrun_cohort", nodes, stage=matched[0] if matched else None,
            )]
        rows = [
            row for stage in matched
            for row in retrieve.stage_findings(conn, employee, "stage_overrun_cohort", nodes, stage=stage)
        ]
        by_evidence: dict[tuple[int, ...], Verified] = {}
        for row in sorted(rows, key=lambda row: row.days_lost, reverse=True):
            by_evidence.setdefault(row.verified.evidence_ids, row.verified)
        return list(by_evidence.values())
    if shape == "blast_radius":
        slip = request.slip_days
        if slip is None and (match := re.search(r"(\d+(?:\.\d+)?)\s*(?:days?\b|天)", request.question, re.I)):
            slip = float(match[1])
        if slip is not None and 0 < slip <= 3650:
            return retrieve.dependencies(conn, employee, nodes, Decimal(str(slip)))
    return []


def respond(
    shape: Shape, evidence: list[Verified], abstention: Abstention | None,
    continuation: FileContinuation | None = None,
) -> AnswerResponse:
    if abstention == "withheld_no_existence_leak":
        abstention = "not_recorded"
    messages: dict[PublicAbstention, str] = {
        "not_recorded": "Not found in the records Oracle can use.",
        "not_collected_in_coverage": "Oracle has no verified collection coverage for this question.",
        "search_timed_out": "The search timed out. Please try again.",
    }
    return AnswerResponse(shape=shape, sentences=[Sentence.model_validate(v.sentence, from_attributes=True) for v in evidence],
                          abstention=abstention, message=messages[abstention] if abstention else None, continuation=continuation)


def _uncovered(conn: retrieve.DB, shape: Shape) -> bool:
    # Coverage is a company-wide connector measurement, independent of whether a
    # matching item exists. A withheld record is never probed to classify a miss.
    if shape not in ("trace_work", "what_changed", "stage_variance"):
        return False
    with ledger_access(conn):
        return conn.execute(
            """
            SELECT NOT EXISTS (
                SELECT FROM ops.coverage_window WHERE connector IN ('designflow', 'coldlion')
                  AND scope_key = 'stage_transitions' AND upstream_count = held_count
            )
            """,
        ).fetchone() == (True,)


def search_stage[T](
    conn: retrieve.DB, deadline: float, name: str, run: Callable[[], T], fallback: T,
) -> T:
    """Roll back a stalled stage so completed sections and later requests can proceed."""
    remaining = deadline - monotonic()
    if remaining > 0:
        try:
            with conn.transaction():
                conn.execute("SELECT set_config('statement_timeout', %s, true)",
                             (f"{max(1, int(remaining * 1000))}ms",))
                result = run()
                conn.execute("SET LOCAL statement_timeout = '5s'")
                return result
        except (QueryCanceled, TimeoutError):
            pass
    logger.info("ops_stage_dropped stage=%s reason=timeout", name)
    return fallback


def answer(
    conn: retrieve.DB, employee: UUID | None, request: AnswerRequest, seat: Seat | None = None,
    *, record_cost: Callable[[Decimal], None] | None = None,
) -> AnswerResponse:
    started = monotonic()
    deadline = started + SEARCH_SECONDS
    shape = request.shape or classify(request.question)
    version = current_ops_rights_version(conn)
    if version is None:
        raise EvidenceWithheld("operational rights unavailable")
    abstention: Abstention | None = None
    final: list[Verified] = []
    cost = Decimal(0)
    retrieval_ms = 0
    evidence_rejected = False
    continuation = None

    try:
        with conn.transaction():
            file_id = int(request.file_id) if request.file_id else None
            historical = request.valid_as_of is not None or request.known_as_of is not None
            if file_id is None and not historical and not request.code:
                file_id = search_stage(conn, deadline, "file_binding",
                                       lambda: retrieve.resolve_file(conn, employee, request.question), None)
            if file_id is not None:
                page: list[Verified] = search_stage(conn, deadline, "file_spans", lambda: retrieve.file_page(
                    conn, employee, file_id, int(request.after_span_id) if request.after_span_id else None,
                    FILE_PAGE_SIZE + 1,
                ), [])
                final = page[:FILE_PAGE_SIZE]
                if len(page) > FILE_PAGE_SIZE:
                    receipt = final[-1].sentence.citations[0]
                    if isinstance(receipt, Said):
                        continuation = FileContinuation(file_id=str(file_id), after_span_id=receipt.evidence_span_id)
            else:
                keys = [request.code] if request.code else retrieve.question_keys(request.question)
                nodes: tuple[int, ...] = search_stage(conn, deadline, "work_binding", lambda: retrieve.resolve(conn, keys), ())
                subject_available = not keys or bool(nodes)
                structured: list[Verified] = search_stage(conn, deadline, "structured", lambda: _structured(
                    conn, employee, request, shape, nodes,
                ), []) if not historical and subject_available else []
                beliefs: list[tuple[int, retrieve.BeliefEvidence]] = search_stage(conn, deadline, "beliefs", lambda: retrieve.visible_beliefs(
                    conn, employee, valid_as_of=request.valid_as_of, known_as_of=request.known_as_of,
                    question=request.question, nodes=nodes, exact_key_only=not subject_available,
                ), []) if (subject_available or request.code is None) else []
                corrections: list[Verified] = [row for _, row in beliefs if row.corrected]
                if request.code and not nodes:
                    abstention = "not_recorded"
                elif historical or corrections:
                    historical_rows: list[Verified] = [row for _, row in beliefs]
                    final = (historical_rows if historical else corrections)[:12]
                elif structured and shape in ("trace_work", "what_changed", "stage_variance", "blast_radius"):
                    retrieval_ms = round((monotonic() - started) * 1000)
                    final = [*structured[:12], *(row for _, row in beliefs)][:12]
                else:
                    purpose = Purpose(shape, search_stage(conn, deadline, "roles",
                                                           lambda: retrieve.roles(conn, employee), ()), nodes)
                    vector = seat.embed(request.question) if seat and seat.embed and monotonic() < deadline else None
                    work_keys = () if subject_available else keys
                    hybrid: list[Verified] = search_stage(conn, deadline, "hybrid", lambda: retrieve.hybrid(
                        conn, employee, request.question, vector or None, work_keys=work_keys,
                    ), [])
                    if retrieve.is_restricted(conn):
                        hybrid.extend(search_stage(conn, deadline, "private_references", lambda: retrieve.private_matches(
                            conn, employee, request.question, vector or None, work_keys=work_keys,
                        ), []))
                    retrieval_ms = round((monotonic() - started) * 1000)
                    ranked, rerank_cost = select(seat.rerank if seat and monotonic() < deadline else None,
                                                  request.question, purpose, hybrid, 12)
                    cost += rerank_cost
                    evidence_rejected = bool(hybrid and not ranked)
                    if shape == "rule_vs_practice":
                        ranked.sort(key=lambda v: v.sentence.badge != "Certified Business Rule")
                    candidates = [*structured[:12], *ranked, *(row for _, row in beliefs)]
                    final, synthesis_cost = select(
                        seat.synthesize if seat and monotonic() < deadline else None,
                        request.question, purpose, candidates, 12,
                    )
                    cost += synthesis_cost
                    evidence_rejected = evidence_rejected or bool(candidates and not final)

            if final:
                # These are receipt checks, including restricted span IDs and private references.
                with ledger_access(conn):
                    check_ops_evidence_access(
                        conn, (eid for result in final for eid in result.evidence_ids), employee, version,
                    )
            elif monotonic() >= deadline:
                abstention = "search_timed_out"
            elif abstention is None:
                if file_id is not None or evidence_rejected:
                    abstention = "not_recorded"
                else:
                    abstention = "not_collected_in_coverage" if _uncovered(conn, shape) else "not_recorded"
    except (QueryCanceled, TimeoutError):
        logger.info("ops_stage_dropped stage=answer reason=timeout")
        final = []
        continuation = None
        abstention = "search_timed_out"
    except EvidenceWithheld:
        final = []
        continuation = None
        abstention = "withheld_no_existence_leak"

    ids = sorted({eid for value in final for eid in value.evidence_ids})
    if record_cost is not None:
        record_cost(cost)
    # Service calls have no employee ID. MCP records their usage in its own ledger.
    if employee is not None:
        with ledger_access(conn):
            conn.execute(
                """
                INSERT INTO ops.query_trace
                  (id, employee_id, evidence_ids, retrieval_ms, total_ms, model_seat,
                   token_cost_usd, rights_version, abstention_code)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (uuid4(), employee, ids, retrieval_ms, round((monotonic() - started) * 1000),
                 seat.name if seat else None, cost, version, abstention),
            )
    return respond(shape, final, abstention, continuation)
