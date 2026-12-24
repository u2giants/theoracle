"""Bottlenecks and single points of failure, widest first (#520 I1, I2)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends

from brain.api.deps import User, current_user
from brain.db import get_pool
from brain.insights import load_insights

router = APIRouter()


@router.get("/insights")
def get_insights(user: Annotated[User, Depends(current_user)]) -> dict[str, Any]:
    with get_pool().connection() as conn:
        return {"insights": load_insights(conn, user.employee_id)}
