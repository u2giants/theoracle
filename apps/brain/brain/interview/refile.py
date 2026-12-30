"""Move an interview answer to the question it was really given to (#520, #604).

Before replies were matched on the quoted message, an answer went to whatever
question was asked last. The reply still carries the quoted message's send time,
and that names the right question: the last one sent to that person at or just
before it. The send log still knows that when the question was asked again or put back.
When no question can be named, none is guessed: the answer is kept on its own words and no
longer stands under a question it does not answer.

Queued by hand as an ``interview_tick`` job: ``{"mode": "refile"}`` only lists what is
wrong, and with ``"apply": true`` it repairs it. Nothing queues it by itself and it
messages nobody. The counts and the rows as they were are kept with the job, never in the
log. The wrong source is withdrawn, not deleted.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from psycopg.types.json import Json

from brain.api.sources import ingest_bytes
from brain.db import get_pool
from brain.intake.retract import retract_or_delete_source_data
from brain.interview import profile
from brain.interview.converse import transcript_text

logger = logging.getLogger(__name__)

# Messages in one batch left about a second apart, each after its row was stamped.
_LOST_QUESTION = "(The question this answers was not kept.)"

_WRONG = """
WITH a AS (
  SELECT q.*, to_timestamp(substring(q.answer FROM 'messageId="(\\d+)"')::bigint / 1000.0) AS sent
  FROM cmap.open_question q
  WHERE q.state = 'answered' AND q.answer LIKE '%<quoted messageId=%'
)
SELECT a.id::text AS wrong_id, a.answer, a.asked_at, a.answered_at,
       a.answer_source_id::text AS source_id, a.target_employee_id::text AS employee_id,
       r.id::text AS right_id, r.question AS right_question, r.state AS right_state,
       r.sent_at AS right_asked_at, s.title, s.effective_date, s.date_origin
FROM a JOIN cmap.source s ON s.id = a.answer_source_id AND s.retracted_at IS NULL
LEFT JOIN LATERAL (
  SELECT o.id, o.question, o.state, o.answer, t.at AS sent_at
  FROM (SELECT id, asked_at FROM cmap.open_question
        WHERE target_employee_id = a.target_employee_id
        UNION ALL
        SELECT question_id, sent_at FROM cmap.interview_send
        WHERE employee_id = a.target_employee_id) t(id, at)
  JOIN cmap.open_question o ON o.id = t.id
  WHERE t.at BETWEEN a.sent - interval '3 seconds' AND a.sent
  ORDER BY t.at DESC LIMIT 1
) r ON true
WHERE a.asked_at NOT BETWEEN a.sent - interval '3 seconds' AND a.sent + interval '1 second'
  -- A later resend can replace asked_at. Give the original send the same tolerance.
  AND NOT EXISTS (
    SELECT 1 FROM cmap.interview_send h
    WHERE h.question_id = a.id AND h.employee_id = a.target_employee_id
      AND h.sent_at BETWEEN a.sent - interval '3 seconds' AND a.sent + interval '1 second'
  )
  -- Match first. An occupied question must not expose an earlier neighbour.
  AND r.answer IS NULL AND r.state IS DISTINCT FROM 'answered'
ORDER BY a.answered_at
"""


def misfiled(conn: Any) -> list[dict[str, Any]]:
    """Answers whose quoted message is not the question they are filed under."""
    cur = conn.execute(_WRONG)
    names = [c.name for c in cur.description]
    return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]


def refile(row: dict[str, Any]) -> str | None:
    """Store the answer under its real question, if known, and withdraw the wrong source."""
    with get_pool().connection() as conn:
        employee = conn.execute(
            "SELECT name FROM public.employees WHERE id = %s", (row["employee_id"],)
        ).fetchone()
    if employee is None:
        raise LookupError(f"employee {row['employee_id']} is not in the directory")
    name = employee[0]
    answer = re.sub(r"<quoted [^>]*>\s*", "", row["answer"]).strip()
    with get_pool().connection() as conn:
        # A previous repair in this batch may already have filled the same slot.
        if row["right_id"] is not None and conn.execute(
            "SELECT 1 FROM cmap.open_question WHERE id = %s AND answer IS NULL "
            "AND state <> 'answered' FOR UPDATE",
            (row["right_id"],),
        ).fetchone() is None:
            return None
        source = ingest_bytes(
            kind="transcript",
            title=row["title"],
            original_filename=f"interview-answer-{row['right_id'] or row['wrong_id']}.txt",
            data=(
                profile.transcript_header(row["employee_id"], name)
                + transcript_text(row["right_question"] or _LOST_QUESTION, name, answer)
            ).encode("utf-8"),
            department_hint=profile.department_hint(row["employee_id"]),
            effective_date=row["effective_date"],
            date_origin=row["date_origin"],
            uploaded_by=None,
        )
        conn.execute(
            "UPDATE cmap.open_question SET state = 'answered', answer = %s, answered_at = %s, "
            "answer_source_id = %s, target_employee_id = %s, asked_at = %s WHERE id = %s",
            (answer, row["answered_at"], source["id"], row["employee_id"],
             row["right_asked_at"], row["right_id"]),
        )
        # Nobody has answered this one yet. Its documents may not be known: then it
        # is hidden, not shown to everyone (#2342).
        conn.execute(
            "UPDATE cmap.open_question SET state = 'open', answer = NULL, answered_at = NULL, "
            "asked_at = NULL, answer_source_id = NULL, "
            "source_ids = COALESCE(source_ids, '{}') WHERE id = %s",
            (row["wrong_id"],),
        )
        retract_or_delete_source_data(conn, [row["source_id"]])
        conn.commit()
    return str(source["id"])


def handle_refile(job: dict[str, Any]) -> None:
    """List the misfiled answers; with ``apply``, repair them."""
    payload = job.get("payload") or {}
    with get_pool().connection() as conn:
        rows = misfiled(conn)
    # A retry no longer finds what the first try repaired, so it keeps that try's record.
    stats = payload.get("stats") or {
        "misfiled": len(rows),
        "with_match": sum(row["right_id"] is not None for row in rows),
        "refiled": [],
        "rows_before": [{k: str(v) if v is not None else None for k, v in r.items()} for r in rows],
    }
    _save_stats(job, stats)
    if payload.get("apply") is True:
        for row in rows:
            source_id = refile(row)
            if source_id is None:
                continue
            stats["refiled"].append({"wrong_id": row["wrong_id"], "source_id": source_id})
            _save_stats(job, stats)
    logger.info(
        "interview refile %s: %s misfiled, %s with a match, %s refiled",
        job.get("id"), stats["misfiled"], stats["with_match"], len(stats["refiled"]),
    )


def _save_stats(job: dict[str, Any], stats: dict[str, Any]) -> None:
    with get_pool().connection() as conn:
        conn.execute(
            "UPDATE cmap.job SET payload = jsonb_set(payload, '{stats}', %s::jsonb) WHERE id = %s",
            (Json(stats), job["id"]),
        )
        conn.commit()
