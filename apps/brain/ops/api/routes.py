"""Typed, employee-authenticated endpoints for operational work."""

from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Request
from pydantic import Field

from brain.api.deps import User, current_user
from ops.answer import retrieve
from ops.answer.models import configured_seat
from ops.answer.router import AnswerRequest, AnswerResponse, Seat, answer
from ops.answer.verify import ContractModel, OpsID, Sentence
from ops.beliefs import correct_claim_version
from ops.db import connect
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
    seat = cast(Seat | None, getattr(request.app.state, "ops_answer_seat", None))
    with connect() as conn:
        return answer(conn, UUID(employee.employee_id), body, seat or configured_seat())


@router.get("/needs-attention", operation_id="needsAttention")
def needs_attention(employee: Employee) -> AttentionResponse:
    employee_id = UUID(employee.employee_id)
    with connect() as conn:
        overdue = retrieve.obligations(conn, employee_id, overdue=True)
        stages = retrieve.stage_findings(conn, employee_id, "open_stage_overdue", today=True)
        projected: list[Sentence] = []
        for stage in stages[:12]:
            if stage.subject_node is not None:
                for result in retrieve.dependencies(
                    conn, employee_id, (stage.subject_node,), stage.days_lost, projected_only=True,
                ):
                    projected.append(Sentence(
                        finding=result.sentence.finding,
                        badge="Observed Practice",
                        citations=[*result.sentence.citations, *stage.verified.sentence.citations],
                    ))
        return AttentionResponse(
            overdue_obligations=[row.sentence for row in overdue],
            stage_overdue=[row.verified.sentence for row in stages], projected_breaches=projected[:60],
        )


@router.get("/work/{code}", operation_id="followWork")
def follow_work(employee: Employee, code: Annotated[str, Path(min_length=1, max_length=160)]) -> WorkResponse:
    employee_id = UUID(employee.employee_id)
    with connect() as conn:
        nodes = retrieve.resolve(conn, (code,))
        return WorkResponse(
            timeline=[row.sentence for row in retrieve.timeline(conn, employee_id, nodes)],
            dependencies=[row.sentence for row in retrieve.dependency_list(conn, employee_id, nodes)],
        )


@router.get("/patterns", operation_id="patterns")
def patterns(employee: Employee) -> PatternsResponse:
    employee_id = UUID(employee.employee_id)
    with connect() as conn:
        return PatternsResponse(
            stage_variances=[row.verified.sentence for row in retrieve.stage_findings(
                conn, employee_id, "stage_overrun_cohort",
            )],
            misrouted_asks=[row.sentence for row in retrieve.misrouted(conn, employee_id)],
            beliefs=[Belief(claim_version_id=str(version), evidence=row.sentence)
                     for version, row in retrieve.visible_beliefs(conn, employee_id)],
        )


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
    with connect() as conn:
        lock_graph_writes(conn)
        # Serialize with operational rights changes through the correction transaction.
        conn.execute("SELECT rights_version FROM ops.privacy_state WHERE singleton FOR SHARE")
        if not retrieve.visible_beliefs(conn, employee_id, version):
            raise HTTPException(404, "Not found")
        replacement = correct_claim_version(
            conn, version, new_statement=body.statement, reason=body.reason, employee_id=employee_id,
        )
        return CorrectionResponse(claim_version_id=str(replacement))

