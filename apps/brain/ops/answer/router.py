"""Route employee questions and record text-free query telemetry."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from psycopg.errors import QueryCanceled
from pydantic import Field

from ops.answer import retrieve
from ops.answer.rerank import Embedder, Purpose, Selector, select
from ops.answer.verify import ContractModel, Sentence, Verified
from ops.events_sync import APPROVAL_STAGES
from ops.privacy import (
    EvidenceWithheld,
    check_ops_evidence_access,
    current_ops_rights_version,
)

type Shape = Literal[
    "trace_work", "open_obligations", "stage_variance", "blast_radius",
    "owner_or_decider", "rule_vs_practice", "what_changed", "find_precedent",
]
type PublicAbstention = Literal["not_recorded", "not_collected_in_coverage", "search_timed_out"]
type Abstention = PublicAbstention | Literal["withheld_no_existence_leak"]


class AnswerRequest(ContractModel, str_strip_whitespace=True):
    question: Annotated[str, Field(min_length=1, max_length=2000)]
    shape: Shape | None = None
    code: Annotated[str, Field(min_length=1, max_length=160)] | None = None
    slip_days: Annotated[float, Field(gt=0, le=3650)] | None = None


class AnswerResponse(ContractModel):
    shape: Shape
    sentences: list[Sentence]
    abstention: PublicAbstention | None
    message: str | None


@dataclass(frozen=True)
class Seat:
    name: str
    embed: Embedder | None = None
    rerank: Selector | None = None
    synthesize: Selector | None = None

    def __post_init__(self) -> None:
        if re.fullmatch(r"[a-z][a-z0-9_]{0,63}", self.name) is None:
            raise ValueError("a configured seat name is required")


_PATTERNS: tuple[tuple[Shape, str], ...] = (
    ("blast_radius", r"blast radius|what breaks|what .*delay|downstream|影响"),
    ("owner_or_decider", r"who .*\b(?:owns|decides|approve|responsible)|谁.*(?:批准|负责)"),
    ("open_obligations", r"overdue|past due|stuck|waiting on|open obligations|逾期|待办"),
    ("stage_variance", r"variance|overrun|actual.*budget|past budget|超期|预算"),
    ("rule_vs_practice", r"rule|policy|sop|practice|规则|规定"),
    ("what_changed", r"what changed|changes? since|有什么变化|变更"),
    ("trace_work", r"trace|timeline|follow the work|where is|进度|跟踪"),
)


def classify(question: str) -> Shape:
    for shape, pattern in _PATTERNS:
        if re.search(pattern, question, re.IGNORECASE):
            return shape
    return "find_precedent"


def _structured(
    conn: retrieve.DB, employee: UUID, request: AnswerRequest, shape: Shape, nodes: tuple[int, ...],
) -> list[Verified]:
    if shape in ("trace_work", "what_changed"):
        return retrieve.timeline(conn, employee, nodes, recent=shape == "what_changed")
    if shape in ("owner_or_decider", "open_obligations"):
        owned = shape == "owner_or_decider"
        # An assigned role does not establish decision authority.
        if owned and (not nodes or re.search(r"\b(?:decides?\b|approves?\b)|批准", request.question, re.I)):
            return []
        overdue = bool(re.search(r"\boverdue\b|past due|逾期", request.question, re.I))
        return retrieve.obligations(conn, employee, nodes, overdue=overdue, owned=owned)
    if shape == "stage_variance":
        stage = next((name for name in (*APPROVAL_STAGES, "Group of Samples", "Sample", "3D sampling")
                      if re.search(rf"(?<!\w){re.escape(name)}(?!\w)", request.question, re.IGNORECASE)), None)
        return [row.verified for row in retrieve.stage_findings(
            conn, employee, "stage_overrun_cohort", nodes, stage=stage,
        )]
    if shape == "blast_radius":
        slip = request.slip_days
        if slip is None and (match := re.search(r"(\d+(?:\.\d+)?)\s*(?:days?\b|天)", request.question, re.I)):
            slip = float(match[1])
        if slip is not None and 0 < slip <= 3650:
            return retrieve.dependencies(conn, employee, nodes, Decimal(str(slip)))
    return []


def respond(shape: Shape, evidence: list[Verified], abstention: Abstention | None) -> AnswerResponse:
    if abstention == "withheld_no_existence_leak":
        abstention = "not_recorded"
    messages: dict[PublicAbstention, str] = {
        "not_recorded": "Not found in the records Oracle can use.",
        "not_collected_in_coverage": "Oracle has no verified collection coverage for this question.",
        "search_timed_out": "The search timed out. Please try again.",
    }
    return AnswerResponse(shape=shape, sentences=[v.sentence for v in evidence],
                          abstention=abstention, message=messages[abstention] if abstention else None)


def _period(question: str, now: datetime) -> tuple[datetime, datetime] | None:
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    dates = re.findall(r"\b\d{4}-\d{2}-\d{2}\b", question)
    if dates:
        try:
            start = datetime.fromisoformat(dates[0]).replace(tzinfo=now.tzinfo)
            last = datetime.fromisoformat(dates[-1]).replace(tzinfo=now.tzinfo)
            end = now if re.search(r"\bsince\b|以来", question, re.I) else last + timedelta(days=1)
            return (start, min(end, now)) if start < min(end, now) else None
        except (ValueError, OverflowError):
            return None
    if re.search(r"yesterday|昨天", question, re.I):
        return today - timedelta(days=1), today
    if match := re.search(r"(?:last|past) (\d{1,4}) days?", question, re.I):
        days = int(match[1])
        return (now - timedelta(days=days), now) if days else None
    if re.search(r"\b(?:since|last|past|week|month|year|20\d\d)\b|上周|上月|去年", question, re.I):
        return None
    return today, now


def _uncovered(conn: retrieve.DB, shape: Shape, question: str) -> bool:
    # Coverage is a company-wide connector measurement, independent of whether a
    # matching item exists. A withheld record is never probed to classify a miss.
    if shape not in ("trace_work", "what_changed", "stage_variance"):
        return False
    period = _period(question, datetime.now(ZoneInfo("America/New_York")))
    if period is None:
        return True
    return conn.execute(
        """
        SELECT NOT EXISTS (
            SELECT FROM ops.coverage_window WHERE connector IN ('designflow', 'coldlion')
              AND scope_key = 'stage_transitions' AND upstream_count = held_count
            GROUP BY connector
            HAVING range_agg(tstzrange(window_start, window_end)) @> tstzrange(%s, %s)
        )
        """, period,
    ).fetchone() == (True,)


def answer(
    conn: retrieve.DB, employee: UUID, request: AnswerRequest, seat: Seat | None = None,
    *, report_cost: Callable[[float], None] | None = None,
) -> AnswerResponse:
    started = monotonic()
    shape = request.shape or classify(request.question)
    version = current_ops_rights_version(conn)
    if version is None:
        raise EvidenceWithheld("operational rights unavailable")
    abstention: Abstention | None = None
    final: list[Verified] = []
    cost = Decimal(0)
    retrieval_ms = 0
    try:
        with conn.transaction():
            conn.execute("SET LOCAL statement_timeout = '5s'")
            keys = [request.code] if request.code else retrieve.question_keys(request.question)
            nodes = retrieve.resolve(conn, keys)
            purpose = Purpose(shape, retrieve.roles(conn, employee), nodes)
            # A scope that did not resolve must never widen to all obligations or cohorts.
            structured = _structured(conn, employee, request, shape, nodes) if not keys or nodes else []
            vector = seat.embed(request.question) if seat and seat.embed else None
            hybrid = retrieve.hybrid(conn, employee, request.question, vector)
            retrieval_ms = round((monotonic() - started) * 1000)
            ranked, rerank_cost = select(seat.rerank if seat else None, request.question, purpose, hybrid, 12)
            cost += rerank_cost
            if shape == "rule_vs_practice":
                ranked.sort(key=lambda v: v.sentence.badge != "Certified Business Rule")
            candidates = [*structured[:12], *ranked]
            final, synthesis_cost = select(
                seat.synthesize if seat else None, request.question, purpose, candidates, 12,
            )
            cost += synthesis_cost
            if final:
                check_ops_evidence_access(
                    conn, (eid for result in final for eid in result.evidence_ids), employee, version,
                )
            else:
                abstention = "not_collected_in_coverage" if _uncovered(conn, shape, request.question) else "not_recorded"
    except (QueryCanceled, TimeoutError):
        final = []
        abstention = "search_timed_out"
    except EvidenceWithheld:
        final = []
        abstention = "withheld_no_existence_leak"

    ids = sorted({eid for value in final for eid in value.evidence_ids})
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
    if report_cost:
        report_cost(float(cost))
    return respond(shape, final, abstention)

