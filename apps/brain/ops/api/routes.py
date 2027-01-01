"""Typed, employee-authenticated endpoints for operational work."""

from typing import Annotated, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from pydantic import Field

from brain.api.deps import User, current_user
from ops.answer import retrieve
from ops.answer.retrieve import Sentence
from ops.answer.router import AnswerRequest, AnswerResponse, Seat, answer
from ops.answer.verify import ContractModel, OpsID, Verified
from ops.beliefs import correct_claim_version
from ops.db import ledger_access, pooled
from ops.graph_store import lock_graph_writes

router = APIRouter(prefix="/ops", tags=["ops"])
type Employee = Annotated[User, Depends(current_user)]


class AttentionResponse(ContractModel):
    overdue_obligations: list[Sentence]
    stage_overdue: list[Sentence]
    projected_breaches: list[Sentence]


class WorkResponse(ContractModel):
    timeline: list[Sentence]
    dependencies: list[Sentence]


class Belief(ContractModel):
    claim_version_id: OpsID
    evidence: Sentence


class PatternsResponse(ContractModel):
    stage_variances: list[Sentence]
    misrouted_asks: list[Sentence]
    beliefs: list[Belief]


class CorrectionRequest(ContractModel, str_strip_whitespace=True):
    statement: Annotated[str, Field(min_length=1, max_length=2000)]
    reason: Annotated[str, Field(min_length=1, max_length=2000)]


class CorrectionResponse(ContractModel):
    claim_version_id: OpsID


@router.post("/answer", operation_id="answer")
def ask(body: AnswerRequest, employee: Employee, request: Request) -> AnswerResponse:
    seat = answer_seat(request)
    employee_id = UUID(employee.employee_id)
    with pooled(restricted=True, employee_id=employee_id) as conn:
        return answer(conn, employee_id, body, seat)


def _sentence(row: Verified) -> Sentence:
    return Sentence.model_validate(row.sentence, from_attributes=True)


def answer_seat(request: Request) -> Seat | None:
    return cast(Seat | None, getattr(request.app.state, "ops_answer_seat", None))


@router.get("/needs-attention", operation_id="needsAttention")
def needs_attention(
    employee: Employee, section: Literal["obligations", "stages", "projected"] | None = None,
) -> AttentionResponse:
    employee_id = UUID(employee.employee_id)
    with pooled(restricted=True, employee_id=employee_id) as conn:
        overdue = retrieve.obligations(conn, employee_id, overdue=True) if section in (None, "obligations") else []
        stages = retrieve.stage_findings(
            conn, employee_id, "open_stage_overdue", today=True,
        ) if section in (None, "stages", "projected") else []
        projected: list[Sentence] = []
        if section in (None, "projected"):
            for stage in stages[:12]:
                if stage.subject_node is not None:
                    for result in retrieve.dependencies(
                        conn, employee_id, (stage.subject_node,), stage.days_lost, projected_only=True,
                    ):
                        projected.append(Sentence(
                            finding=result.sentence.finding,
                            badge="Observed Practice",
                            citations=[*_sentence(result).citations, *_sentence(stage.verified).citations],
                        ))
        return AttentionResponse(
            overdue_obligations=[_sentence(row) for row in overdue],
            stage_overdue=[_sentence(row.verified) for row in stages] if section != "projected" else [],
            projected_breaches=projected[:60],
        )


type WorkSection = Literal["timeline", "dependencies"]


def work_for(employee: UUID | None, code: str, section: WorkSection | None = None) -> WorkResponse:
    with pooled(restricted=True, employee_id=employee) as conn:
        nodes = retrieve.resolve(conn, (code,))
        return WorkResponse(
            timeline=[_sentence(row) for row in retrieve.timeline(conn, employee, nodes)]
            if section != "dependencies" else [],
            dependencies=[_sentence(row) for row in retrieve.dependency_list(conn, employee, nodes)]
            if section != "timeline" else [],
        )


@router.get("/work/{code}", operation_id="followWork")
def follow_work(
    employee: Employee, code: Annotated[str, Path(min_length=1, max_length=160)],
    section: WorkSection | None = None,
) -> WorkResponse:
    return work_for(UUID(employee.employee_id), code, section)


type PatternSection = Literal["variances", "misrouted", "beliefs"]


def patterns_for(employee: UUID | None, section: PatternSection | None = None) -> PatternsResponse:
    with pooled(restricted=True, employee_id=employee) as conn:
        return PatternsResponse(
            stage_variances=[_sentence(row.verified) for row in retrieve.stage_findings(
                conn, employee, "stage_overrun_cohort",
            )] if section in (None, "variances") else [],
            misrouted_asks=[_sentence(row) for row in retrieve.misrouted(conn, employee)]
            if section in (None, "misrouted") else [],
            beliefs=[Belief(claim_version_id=str(version), evidence=_sentence(row))
                     for version, row in retrieve.visible_beliefs(conn, employee)]
            if section in (None, "beliefs") else [],
        )


@router.get("/patterns", operation_id="patterns")
def patterns(employee: Employee, section: PatternSection | None = None) -> PatternsResponse:
    return patterns_for(UUID(employee.employee_id), section)


@router.post("/beliefs/{claim_version_id}/correct", operation_id="correctBelief")
def correct(
    body: CorrectionRequest, employee: Employee, request: Request, claim_version_id: OpsID,
) -> CorrectionResponse:
    if request.headers.get("x-viewing-as") == "1":
        raise HTTPException(403, "Read-only while viewing as another employee.")
    employee_id = UUID(employee.employee_id)
    version = int(claim_version_id)
    if version >= 2**63:
        raise HTTPException(404, "Not found")
    with pooled(restricted=True, employee_id=employee_id, lane="worker") as conn:
        with ledger_access(conn):
            lock_graph_writes(conn)
            # Hold through the visibility check and append in the same transaction.
            conn.execute("SELECT rights_version FROM ops.privacy_state WHERE singleton FOR SHARE")
        if not retrieve.visible_beliefs(conn, employee_id, version):
            raise HTTPException(404, "Not found")
        with ledger_access(conn):
            try:
                replacement = correct_claim_version(
                    conn, version, new_statement=body.statement, reason=body.reason, employee_id=employee_id,
                )
            except ValueError as exc:
                raise HTTPException(404, "Not found") from exc
        return CorrectionResponse(claim_version_id=str(replacement))

