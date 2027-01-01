"""Publish only verified source projections with typed evidence receipts."""

from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, Field

type Badge = Literal["Certified Business Rule", "Observed Practice"]
type PrivateOrigin = Literal[
    "mail", "teams_chat", "teams_file", "clickup_private_task", "clickup_private_file"
]
PRIVATE_ORIGINS = ("mail", "teams_chat", "teams_file", "clickup_private_task", "clickup_private_file")
type SourceSystem = Literal["DesignFlow", "ColdLion", "ClickUp"]
type SaidOrigin = Literal["workspace_doc", "business_rule", "clickup_public_task",
                          "clickup_doc_restricted", "uploaded_file_restricted"]
type OpsID = Annotated[str, Field(pattern=r"^[1-9][0-9]{0,18}$")]


class ContractModel(BaseModel, extra="forbid"):
    pass


class PrivateReference(ContractModel):
    # This is the existing middleware's safe wire representation of private evidence.
    evidence_id: int
    raw_withheld: Literal[True]
    origin: PrivateOrigin
    said_at: datetime


class Said(ContractModel):
    kind: Literal["said"]
    evidence_span_id: OpsID
    origin: SaidOrigin
    said_at: datetime
    quote: str


class Recorded(ContractModel):
    kind: Literal["recorded"]
    ops_evidence_id: OpsID
    system: SourceSystem
    record_key: str
    occurred_at: datetime


class Coverage(ContractModel):
    start: datetime
    end: datetime
    complete: bool


class WorkedOut(ContractModel):
    kind: Literal["worked out"]
    ops_evidence_id: OpsID
    calc_run_id: OpsID
    cohort_n: Annotated[int, Field(ge=1)]
    coverage: Coverage


type Citation = Said | PrivateReference | Recorded | WorkedOut


class Sentence(ContractModel):
    finding: str
    badge: Badge
    citations: Annotated[list[Citation], Field(min_length=1)]


@dataclass(frozen=True)
class Verified:
    """One publishable assertion. Synthesis can select it by index, never rewrite it."""

    sentence: Sentence
    evidence_ids: tuple[int, ...]


def verified(finding: str, citation: Citation, evidence_id: int, *, certified: bool = False) -> Verified:
    return Verified(
        Sentence(
            finding=finding,
            badge="Certified Business Rule" if certified else "Observed Practice",
            citations=[citation],
        ),
        (evidence_id,),
    )
