"""Record a job's model usage on its own row (#2101)."""

from __future__ import annotations

from typing import Any

from psycopg.types.json import Json

from brain.db import get_pool


def record_job_usage(job_id: Any, usage: dict[str, int], *, add: bool = False) -> None:
    """Log the job's model usage into ``cmap.job.payload.usage`` (plan §11).

    ``add`` counts on top of what earlier slices of the same job recorded;
    otherwise the stored usage is replaced.
    """
    if job_id is None or not usage:
        return
    with get_pool().connection() as conn:
        if add:
            row = conn.execute(
                "SELECT payload->'usage' FROM cmap.job WHERE id = %s FOR UPDATE",
                (job_id,),
            ).fetchone()
            prior = row[0] or {} if row else {}
            usage = {
                **prior,
                **{key: prior.get(key, 0) + count for key, count in usage.items()},
            }
        conn.execute(
            "UPDATE cmap.job SET payload = jsonb_set(payload, '{usage}', %s::jsonb) "
            "WHERE id = %s",
            (Json(usage), job_id),
        )
        conn.commit()
