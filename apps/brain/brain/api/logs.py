"""Read the kept service log with a credential that can do nothing else (#2601)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import AwareDatetime

from brain import kept_log
from brain.api.deps import require_log_reader
from brain.config import get_settings

router = APIRouter()


@router.get("/logs", include_in_schema=False, dependencies=[Depends(require_log_reader)])
def service_log(
    response: Response,
    since: AwareDatetime | None = None,
    until: AwareDatetime | None = None,
    contains: Annotated[str, Query(max_length=200)] = "",
    limit: Annotated[int, Query(ge=0, le=10_000)] = 200,
) -> dict[str, Any]:
    """Count the matching lines (the last hour by default) and return the newest."""
    folder = get_settings().brain_log_dir
    if folder is None:
        raise HTTPException(status_code=503, detail="BRAIN_LOG_DIR is not set")
    response.headers["Cache-Control"] = "no-store"
    until = until or datetime.now(UTC)
    return kept_log.read(
        folder,
        since=since or until - timedelta(hours=1),
        until=until,
        contains=contains,
        limit=limit,
    )
