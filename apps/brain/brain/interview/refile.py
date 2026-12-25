"""Move an interview answer to the question it was really given to (#520, #604).

Before replies were matched on the quoted message, an answer went to whatever
question was asked last. The reply still carries the quoted message's send time,
and that names the right question: the last one sent to that person at or just
before it. An answer with no such question is only reported, never guessed at.

    python -m brain.interview.refile            lists what is wrong
    python -m brain.interview.refile --apply    repairs it

The wrong source is withdrawn, not deleted, and the rows as they were are printed.
"""

from __future__ import annotations

import json
import re
import sys
from typing import Any

from brain.api.sources import ingest_bytes
from brain.db import get_pool
from brain.intake.retract import retract_or_delete_source_data
from brain.interview import profile
from brain.interview.converse import transcript_text

# Messages in one batch left about a second apart, each after its row was stamped.
_WRONG = """
WITH a AS (
  SELECT q.*, to_timestamp(substring(q.answer FROM 'messageId="(\\d+)"')::bigint / 1000.0) AS sent
  FROM cmap.open_question q
  WHERE q.state = 'answered' AND q.answer LIKE '%<quoted messageId=%'
)
SELECT a.id::text AS wrong_id, a.answer, a.asked_at, a.answered_at,
       a.answer_source_id::text AS source_id, a.target_employee_id::text AS employee_id,
       r.id::text AS right_id, r.question AS right_question, r.state AS right_state,
       s.title, s.effective_date, s.date_origin
FROM a JOIN cmap.source s ON s.id = a.answer_source_id AND s.retracted_at IS NULL
LEFT JOIN LATERAL (
  SELECT o.id, o.question, o.state FROM cmap.open_question o
  WHERE o.target_employee_id = a.target_employee_id AND o.id <> a.id AND o.answer IS NULL
    AND o.asked_at BETWEEN a.sent - interval '3 seconds' AND a.sent
  ORDER BY o.asked_at DESC LIMIT 1
) r ON true
WHERE a.asked_at NOT BETWEEN a.sent - interval '3 seconds' AND a.sent + interval '1 second'
ORDER BY a.answered_at
"""


def misfiled(conn: Any) -> list[dict[str, Any]]:
    """Answers whose quoted message is not the question they are filed under."""
    cur = conn.execute(_WRONG)
    names = [c.name for c in cur.description]
    return [dict(zip(names, row, strict=True)) for row in cur.fetchall()]


def refile(row: dict[str, Any]) -> str:
    """Store the answer under its real question and withdraw the wrong source."""
    with get_pool().connection() as conn:
        employee = conn.execute(
            "SELECT name FROM public.employees WHERE id = %s", (row["employee_id"],)
        ).fetchone()
    if employee is None:
        raise LookupError(f"employee {row['employee_id']} is not in the directory")
    name = employee[0]
    answer = re.sub(r"<quoted [^>]*>\s*", "", row["answer"]).strip()
    source = ingest_bytes(
        kind="transcript",
        title=row["title"],
        original_filename=f"interview-answer-{row['right_id']}.txt",
        data=(
            profile.transcript_header(row["employee_id"], name)
            + transcript_text(row["right_question"], name, answer)
        ).encode("utf-8"),
        department_hint=profile.department_hint(row["employee_id"]),
        effective_date=row["effective_date"],
        date_origin=row["date_origin"],
        uploaded_by=None,
    )
    with get_pool().connection() as conn:
        conn.execute(
            "UPDATE cmap.open_question SET state = 'answered', answer = %s, answered_at = %s, "
            "answer_source_id = %s WHERE id = %s",
            (answer, row["answered_at"], source["id"], row["right_id"]),
        )
        # Nobody has answered this one yet.
        conn.execute(
            "UPDATE cmap.open_question SET state = 'open', answer = NULL, answered_at = NULL, "
            "asked_at = NULL, answer_source_id = NULL WHERE id = %s",
            (row["wrong_id"],),
        )
        retract_or_delete_source_data(conn, [row["source_id"]])
        conn.commit()
    return str(source["id"])


def main(argv: list[str]) -> None:
    """List the misfiled answers; with --apply, repair the ones that have a match."""
    with get_pool().connection() as conn:
        rows = misfiled(conn)
    for row in rows:
        kept = {k: v for k, v in row.items() if k not in ("answer", "title", "right_question")}
        if row["right_id"] is None:
            kept["result"] = "no question matches; left as it is"
        elif "--apply" in argv:
            kept["result"] = f"refiled as source {refile(row)}"
        else:
            kept["result"] = "would refile"
        print(json.dumps(kept, default=str))


if __name__ == "__main__":
    main(sys.argv[1:])
