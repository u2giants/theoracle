"""``/relations/quality`` (#768 Step 3.4). Admin only.

Opening the page never counts: it shows the stored result (#2293)."""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException

from brain.api.deps import User, require_admin
from brain.db import get_pool
from brain.relation_quality import being_counted, queue_count, stored_quality

router = APIRouter()


@router.get("/relations/quality")
def relations_quality(
    user: Annotated[User, Depends(require_admin)], function_id: str | None = None
) -> dict[str, Any]:
    """The newest stored count, for the whole map or as seen by one function."""
    del user
    if function_id is not None:
        try:
            function_id = str(UUID(function_id))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="bad function_id") from exc
    with get_pool().connection() as conn:
        stored = stored_quality(conn)
        counting = being_counted(conn)
    if stored is None:
        return {"counted_at": None, "counting": counting}
    if function_id is not None:
        functions = [row for row in stored["functions"] if row["id"] == function_id]
        if not functions:
            raise HTTPException(status_code=404, detail="function not counted")
        stored["functions"] = functions
        stored["overall"] = functions[0]
        stored["person_role_links"] = functions[0].get("person_role_links")
    return {**stored, "counting": counting}


@router.post("/relations/quality/count")
def count_relations_quality(user: Annotated[User, Depends(require_admin)]) -> dict[str, Any]:
    """Queue a fresh count."""
    del user
    with get_pool().connection() as conn:
        return {"queued": queue_count(conn)}
