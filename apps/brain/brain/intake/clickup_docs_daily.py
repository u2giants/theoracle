"""Read every ClickUp Doc once a day by itself, and notice when that stops (#3150).

ClickUp sends no notice for a Doc, and the task collection never sees one. Each
run lists all Docs again: new and changed pages are stored and read, deleted
pages are withdrawn, and every page gets the audience its place has now.

The last full success is kept in the ClickUp connector's cursor and not in its
``last_success_at``: that one, with its backoff, belongs to the collection of
tasks, which a failing Doc must not slow down.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

import httpx
from psycopg.types.json import Jsonb

from brain.config import Settings
from brain.db import INTAKE_BACKFILL_LANE, get_pool

logger = logging.getLogger(__name__)

MODE = "clickup_docs"
SUCCESS_KEY = "clickup_content_docs_at"
# What the last run left: when every Doc was last tried, and the unread ones.
REST_KEY = "clickup_docs_rest"
# An hour less than the day after which a missing success is reported.
RUN_AFTER_HOURS = 23
LATE_AFTER_HOURS = 24
RETRY_MINUTES = 30

_COLLECTED = (
    "FROM cmap.connector_state cs WHERE cs.origin = 'clickup' AND cs.status <> 'paused' "
    "AND EXISTS (SELECT 1 FROM cmap.intake_roster r "
    "WHERE r.active AND 'clickup' = ANY(r.origins)) "
    "AND COALESCE((cs.cursor->>%(key)s)::timestamptz, '-infinity') "
    "< now() - make_interval(hours => %(hours)s)"
)


def queue_when_due(conn: Any) -> bool:
    """Queue the day's run, one at a time; a failed one again after a pause. Caller commits."""
    return (
        conn.execute(
            "INSERT INTO cmap.job (kind, payload, lane) "
            "SELECT 'intake_collect', %(payload)s, %(lane)s "
            f"{_COLLECTED} "
            "AND (cs.backoff_until IS NULL OR cs.backoff_until <= now()) "
            "AND NOT EXISTS (SELECT 1 FROM cmap.job j WHERE j.kind = 'intake_collect' "
            "  AND j.payload->>'mode' = %(mode)s AND (j.state IN ('queued', 'running') "
            "  OR j.finished_at > now() - make_interval(mins => %(retry)s))) "
            "RETURNING id",
            {
                "payload": Jsonb({"mode": MODE}),
                "lane": INTAKE_BACKFILL_LANE,
                "key": SUCCESS_KEY,
                "hours": RUN_AFTER_HOURS,
                "mode": MODE,
                "retry": RETRY_MINUTES,
            },
        ).fetchone()
        is not None
    )


def without_success(conn: Any) -> list[dict[str, Any]]:
    """The Docs reading, when a day passed without a full success; else nothing."""
    return [
        {"stage": MODE, "last_success_at": last}
        for (last,) in conn.execute(
            f"SELECT cs.cursor->>%(key)s {_COLLECTED}",
            {"key": SUCCESS_KEY, "hours": LATE_AFTER_HOURS},
        ).fetchall()
    ]


def run(
    settings: Settings,
    *,
    client: httpx.Client | None = None,
    download_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Read all Docs and the files their pages show; counts only in the report.

    Anything unread raises, so the job fails and no success is recorded. The
    retries then read only the rest, until a day after the last whole reading.
    """
    from brain.intake import clickup_docs, clickup_files
    from brain.intake.sizing import CLICKUP, get_retry

    if client is None:
        if not settings.clickup_api_token:
            raise RuntimeError("CLICKUP_API_TOKEN is not set")
        with (
            httpx.Client(
                headers={"Authorization": settings.clickup_api_token}, timeout=60
            ) as api,
            httpx.Client(timeout=120) as files,
        ):
            return run(settings, client=api, download_client=files)
    teams = get_retry(client, f"{CLICKUP}/team").json().get("teams") or []
    if not teams:
        raise RuntimeError("no_clickup_workspace")
    workspace_id = str(teams[0]["id"])
    with get_pool(settings).connection() as conn:
        rest = conn.execute(
            "SELECT cursor->%(rest)s FROM cmap.connector_state WHERE origin = 'clickup' "
            "AND (cursor->%(rest)s->>'at')::timestamptz "
            "> now() - make_interval(hours => %(hours)s)",
            {"rest": REST_KEY, "hours": RUN_AFTER_HOURS},
        ).fetchone()
        tried_at = rest[0]["at"] if rest else datetime.now(UTC).isoformat()
        unread: dict[str, Exception] = {}
        report = clickup_docs.sync_workspace_docs(
            conn,
            client,
            workspace_id,
            only=set(rest[0]["docs"]) if rest else None,
            unread=unread,
        )
        media = report.pop("media_links")
        if report.pop("list_meta").get("error_details"):
            # Nothing is kept: only a whole reading withdraws missing Docs.
            raise RuntimeError("ClickUp refused part of the list of Docs")
        report["files"] = 0
        for cand in clickup_files.candidates_from_doc_media(workspace_id, media):
            clickup_files.ingest_attachment_candidate(
                conn, download_client or client, cand
            )
            conn.commit()
            report["files"] += 1
        if unread:
            conn.execute(
                "UPDATE cmap.connector_state SET cursor = cursor || "
                "jsonb_build_object(%s::text, %s::jsonb), updated_at = now() "
                "WHERE origin = 'clickup'",
                (REST_KEY, Jsonb({"at": tried_at, "docs": sorted(unread)})),
            )
            conn.commit()
            logger.warning("clickup docs unread: %d, %s", len(unread), report)
            raise next(iter(unread.values()))
        conn.execute(
            f"UPDATE cmap.connector_state SET cursor = (cursor - '{REST_KEY}') || "
            "jsonb_build_object(%s::text, %s::text), updated_at = now() "
            "WHERE origin = 'clickup'",
            # Not now: the next whole reading is due a day after the last whole one.
            (SUCCESS_KEY, tried_at),
        )
        conn.commit()
    return {"mode": MODE, **report}
