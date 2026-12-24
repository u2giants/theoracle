"""Operational numbers (#520 J1): read them, and load an admin's file.

Nothing here writes to a business system; the only writes are to the brain's
own metric tables.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from brain.api.deps import User, current_user, require_admin
from brain.db import get_pool
from brain.metrics import BadRows, MetricSpec, load_metrics, load_upload

router = APIRouter()


class MetricUpload(BaseModel):
    """A monthly CSV and what its numbers mean."""

    key: str = Field(pattern=r"^[a-z0-9_]{3,80}$")
    name: str = Field(min_length=3, max_length=120)
    unit: str = Field(min_length=1, max_length=40)
    definition: str = Field(min_length=20, max_length=1000)
    source_system: str = Field(min_length=2, max_length=120)
    function_key: str | None = None
    better: Literal["lower", "higher"] | None = None
    period_column: str
    value_column: str
    csv: str = Field(max_length=1_000_000)


@router.get("/metrics")
def get_metrics(user: Annotated[User, Depends(current_user)]) -> dict[str, Any]:
    """Every current metric with its months and its definition."""
    with get_pool().connection() as conn:
        return {"metrics": load_metrics(conn)}


@router.post("/metrics/upload")
def upload_metric(
    body: MetricUpload, user: Annotated[User, Depends(require_admin)]
) -> dict[str, Any]:
    """Store the file's numbers, or refuse it whole and name every bad row."""
    if body.function_key:
        with get_pool().connection() as conn:
            known = conn.execute(
                "SELECT 1 FROM cmap.function WHERE key = %s AND active", (body.function_key,)
            ).fetchone()
        if known is None:
            raise HTTPException(status_code=400, detail="unknown function")
    spec = MetricSpec(**body.model_dump(exclude={"period_column", "value_column", "csv"}))
    try:
        months = load_upload(
            spec, body.csv, body.period_column, body.value_column, user.employee_id
        )
    except BadRows as exc:
        raise HTTPException(status_code=422, detail="\n".join(exc.problems[:100])) from exc
    return {"key": spec.key, "months": months}
