"""Worker drain control endpoints for safe Brain deploys (#734).

Uses ``admin_or_service``: direct Brain calls carrying only ``x-brain-token``
authenticate as ``"service"``, while calls forwarded through the Next.js
``/api/brain/*`` proxy always include ``x-user-id`` and require an active admin
employee.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from brain.api.deps import User, admin_or_service
from brain.worker import DrainOwnerConflict, get_drain_state, set_draining

router = APIRouter()


class DrainBody(BaseModel):
    """Toggle payload for the durable worker drain switch."""

    draining: bool
    reason: str | None = Field(default=None, max_length=500)
    # Release that holds the drain; another owner is refused unless force.
    owner: str | None = Field(default=None, max_length=200)
    force: bool = False


@router.get("/worker/drain", dependencies=[Depends(admin_or_service)])
def read_drain_state() -> dict[str, Any]:
    """Return the durable drain switch state and active ``cmap.job`` counts."""
    return get_drain_state()


@router.put("/worker/drain")
def update_drain_state(
    body: DrainBody,
    user: Annotated[User | None, Depends(admin_or_service)],
) -> dict[str, Any]:
    """Pause or resume main-lane scheduling and job claiming across all lanes."""
    actor = user.auth_user_id if user is not None else "service"
    try:
        return set_draining(
            body.draining,
            reason=body.reason,
            updated_by=actor,
            owner=body.owner,
            force=body.force,
        )
    except DrainOwnerConflict as exc:
        raise HTTPException(
            status_code=409, detail=f"drain is held by {exc.owner}"
        ) from exc
