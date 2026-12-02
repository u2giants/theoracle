"""``GET /relations/quality`` (#768 Step 3.4). Admin only, read-only."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from brain.api.deps import User, require_admin
from brain.db import get_pool
from brain.relation_quality import relation_mix

router = APIRouter()


@router.get("/relations/quality")
def relations_quality(
    user: Annotated[User, Depends(require_admin)], function_id: str | None = None
) -> dict[str, Any]:
    del user
    if function_id is not None:
        try:
            function_id = str(UUID(function_id))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="bad function_id") from exc
    with get_pool().connection() as conn:
        return relation_mix(conn, function_id)
