"""Worker drain control endpoints for safe Brain deploys (#734).

Uses ``admin_or_service``: direct Brain calls carrying only ``x-brain-token``
authenticate as ``"service"``, while calls forwarded through the Next.js
``/api/brain/*`` proxy always include ``x-user-id`` and require an active admin
employee.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from brain.api.deps import User, admin_or_service
from brain.worker import get_drain_state, set_draining

router = APIRouter()


class DrainBody(BaseModel):
    """Toggle payload for the durable worker drain switch."""

    draining: bool
    reason: str | None = Field(default=None, max_length=500)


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
    return set_draining(body.draining, reason=body.reason, updated_by=actor)
