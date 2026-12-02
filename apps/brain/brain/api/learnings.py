"""Usage-learning admin API (#768 Step 8.2). Admin only.

``GET /learnings`` lists learnings (newest curated first).
``PATCH /learnings/{id}`` rejects one; a rejected learning never boosts and a
later curate run never revives it.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from brain.api.deps import User, require_admin
from brain.config import get_settings
from brain.db import get_pool

router = APIRouter()

_COLUMNS = (
    "id::text, trigger_term, normalized_term, target_kind, target_id::text, "
    "boost, origin, evidence_count, status, curated_at"
)


def _row(row: Any) -> dict[str, Any]:
    return {
        "id": row[0],
        "trigger_term": row[1],
        "normalized_term": row[2],
        "target_kind": row[3],
        "target_id": row[4],
        "boost": float(row[5]),
        "origin": row[6],
        "evidence_count": int(row[7]),
        "status": row[8],
        "curated_at": row[9].isoformat(),
    }


@router.get("/learnings")
def list_learnings(
    user: Annotated[User, Depends(require_admin)],
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> dict[str, Any]:
    del user
    with get_pool().connection() as conn:
        rows = conn.execute(
            f"SELECT {_COLUMNS} FROM cmap.usage_learning "
            "ORDER BY curated_at DESC, id LIMIT %s",
            (limit,),
        ).fetchall()
    return {
        "enabled": get_settings().brain_usage_learning_enabled,
        "learnings": [_row(r) for r in rows],
    }


class LearningPatch(BaseModel):
    status: Literal["rejected"]


@router.patch("/learnings/{learning_id}")
def reject_learning(
    learning_id: UUID,
    body: LearningPatch,
    user: Annotated[User, Depends(require_admin)],
) -> dict[str, Any]:
    del user
    with get_pool().connection() as conn:
        row = conn.execute(
            f"UPDATE cmap.usage_learning SET status = %s, curated_at = now() "
            f"WHERE id = %s RETURNING {_COLUMNS}",
            (body.status, str(learning_id)),
        ).fetchone()
        conn.commit()
    if row is None:
        raise HTTPException(status_code=404, detail="learning not found")
    return _row(row)
