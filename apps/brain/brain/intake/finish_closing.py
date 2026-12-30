"""Finish the closing of documents that were closed without the app's own steps (#2263).

On December 25, 2026 about 1,500 conversations were closed directly in the table.
The words they had left in shared text stayed. Older withdrawals also left process
steps behind, from before a withdrawal reached those.

Job ``finish_closing``. Payload, one of:

- ``source_ids``: these documents;
- ``private``: true, every document closed as private;
- ``withdrawn_since``: a date; the documents withdrawn since then whose words still
  stand in a process step.

It only counts unless ``act`` is true. A run takes at most ``PER_RUN`` documents,
each in its own transaction, and marks the finished ones, so the next run goes on
with the rest; with ``until_done`` a run queues that next one itself. A document
that is open again is never touched.

A document that is closed but not withdrawn gets ``visibility.forget_closed``, the
same steps as when the app closes it, with one difference: a name's description
that records what it was written from, and none of it is this document, stays. One
without a record goes, because nobody can tell. A withdrawn one had all of those but the
process steps, so it gets ``forget_flow_words`` only: the other steps would clear
text that has been written again from open documents since.
"""

from __future__ import annotations

from datetime import date
from typing import Any

import psycopg
from psycopg.types.json import Json

from brain.db import get_pool, insert_job
from brain.flow_words import follow_rebuilt_conversations, forget_flow_words
from brain.intake.retract import (
    WRITTEN_FROM_OTHERS_SQL,
    lock_intake_source_changes,
    preclear_descriptions,
)
from brain.visibility import PRIVATE_PAPER, forget_closed

KIND = "finish_closing"
PER_RUN = 50
MARK = "closing_finished"

# Text of a document that gave way to a copy everyone may read stays with that copy.
_TO_FINISH = (
    "(s.retracted_at IS NOT NULL OR s.visibility_scope <> 'workspace') "
    "AND NOT EXISTS (SELECT 1 FROM cmap.source n WHERE n.id = s.replaced_by "
    "AND n.retracted_at IS NULL AND n.visibility_scope = 'workspace')"
)
_EVIDENCE = (
    "SELECT r.id FROM cmap.chunk c JOIN cmap.relation r ON r.chunk_id = c.id "
    "WHERE c.source_id = ANY(%(ids)s::uuid[]) "
    "UNION ALL SELECT m.id FROM cmap.chunk c JOIN cmap.mention m ON m.chunk_id = c.id "
    "WHERE c.source_id = ANY(%(ids)s::uuid[])"
)
_NAMES = (
    "SELECT DISTINCT m.entity_id AS id FROM cmap.chunk c "
    "JOIN cmap.mention m ON m.chunk_id = c.id "
    "WHERE c.source_id = ANY(%(closed)s::uuid[]) AND m.entity_id IS NOT NULL"
)
# The closed documents only: a withdrawn one changes no description here.
_OTHERS = WRITTEN_FROM_OTHERS_SQL.replace("%(ids)s", "%(closed)s")
_DESCRIBED = (
    f"WITH n AS MATERIALIZED ({_NAMES}) "
    "SELECT count(*) FROM n JOIN cmap.entity e ON e.id = n.id WHERE e.description <> '' AND "
)
_COUNTS = {
    "flow_step": f"WITH e AS MATERIALIZED ({_EVIDENCE}) SELECT count(*) FROM cmap.flow_step s "
    "WHERE EXISTS (SELECT 1 FROM unnest(s.evidence_relation_ids) x(id) JOIN e ON e.id = x.id)",
    "process_flow": "SELECT count(*) FROM cmap.process_flow WHERE sources && %(ids)s::uuid[]",
    # Descriptions that go, those among them without a record, and those that stay.
    "entity": _DESCRIBED + f"NOT {_OTHERS}",
    "entity_no_record": _DESCRIBED + "e.description_sources IS NULL",
    "entity_stays": _DESCRIBED + _OTHERS,
    "translation": f"SELECT count(*) FROM ({_NAMES}) n JOIN cmap.entity e ON e.id = n.id "
    "JOIN cmap.translation t ON t.kind = 'entity' AND t.ref_id = n.id "
    f"WHERE NOT {_OTHERS}",
    # A report whose documents are not known goes with any closing, as in the app.
    "community": "SELECT count(*) FROM cmap.community WHERE report_md IS NOT NULL "
    "AND cardinality(%(closed)s::uuid[]) > 0 AND (source_ids IS NULL "
    "OR source_ids && %(closed)s::uuid[] OR rewrite_sources && %(closed)s::uuid[])",
    "proactive_run": "SELECT count(*) FROM cmap.proactive_run WHERE invalidated_at IS NULL "
    "AND source_ids && %(closed)s::uuid[]",
    "business_term": "SELECT count(*) FROM cmap.business_term WHERE status = 'proposed' "
    "AND updated_by IS NULL AND evidence_source_ids && %(closed)s::uuid[]",
}
# Closing changes no row here: the app hides these from a reader who may not open
# every document behind them. Contradictions work the same way.
_HIDDEN_WHEN_READ = ("open_question", "recommendation", "insight", "gap")


def _find(conn: Any, payload: dict[str, Any]) -> list[tuple[str, bool]]:
    """The documents to finish, each with whether it is withdrawn."""
    ids = payload.get("source_ids")
    since = payload.get("withdrawn_since")
    private = payload.get("private") is True
    if [bool(ids), bool(since), private].count(True) != 1:
        raise ValueError("give one of source_ids, private, withdrawn_since")
    params: dict[str, Any] = {}
    if ids:
        which = "s.id = ANY(%(only)s::uuid[])"
        params["only"] = [str(i) for i in ids]
    elif since:
        which = (
            "s.retracted_at >= %(since)s AND s.id IN (SELECT c.source_id "
            "FROM cmap.flow_step st CROSS JOIN LATERAL unnest(st.evidence_relation_ids) x(id) "
            "LEFT JOIN cmap.relation r ON r.id = x.id LEFT JOIN cmap.mention m ON m.id = x.id "
            "JOIN cmap.chunk c ON c.id = COALESCE(r.chunk_id, m.chunk_id))"
        )
        params["since"] = date.fromisoformat(str(since))
    else:
        which = "s.quarantine_reason = %(private)s AND s.retracted_at IS NULL"
        params["private"] = PRIVATE_PAPER
    if not ids:
        which += " AND NOT COALESCE(s.read_notes, '{}'::jsonb) ? %(mark)s"
        params["mark"] = MARK
    return [
        (str(row[0]), bool(row[1]))
        for row in conn.execute(
            "SELECT s.id, s.retracted_at IS NOT NULL FROM cmap.source s "
            f"WHERE {which} AND {_TO_FINISH} ORDER BY s.id",
            params,
        ).fetchall()
    ]


def count(conn: Any, found: list[tuple[str, bool]]) -> dict[str, Any]:
    """Rows per table that finishing these documents would change."""
    params = {
        "ids": [source_id for source_id, _ in found],
        "closed": [source_id for source_id, withdrawn in found if not withdrawn],
    }

    def number(sql: str) -> int:
        return int(conn.execute(sql, params).fetchone()[0])

    hidden = "SELECT count(*) FROM cmap.{} WHERE source_ids && %(ids)s::uuid[]"
    return {
        **{table: number(sql) for table, sql in _COUNTS.items()},
        "hidden_when_read": {t: number(hidden.format(t)) for t in _HIDDEN_WHEN_READ},
    }


def finish(conn: Any, source_id: str) -> str:
    """Finish one document in the caller's transaction, which the caller commits."""
    look = (
        "SELECT s.retracted_at IS NOT NULL, s.origin, s.external_ref "
        f"FROM cmap.source s WHERE s.id = %s AND {_TO_FINISH}"
    )
    row = conn.execute(look, (source_id,)).fetchone()
    if row is not None and not row[0]:
        preclear_descriptions(conn, [source_id], keep_known=True)  # before the source row is locked
    conn.execute("SET LOCAL lock_timeout = '5s'")
    lock_intake_source_changes(conn)
    row = conn.execute(look + " FOR UPDATE OF s", (source_id,)).fetchone()
    if row is None:
        return "open"
    withdrawn, origin, ref = row
    if withdrawn:
        # A step stays while a live message of its conversation still says it.
        threads = conn.execute(
            "SELECT t.origin, t.thread_key FROM cmap.intake_thread t "
            "JOIN cmap.source l ON l.id = t.source_id AND l.retracted_at IS NULL "
            "AND l.visibility_scope = 'workspace' "
            "WHERE t.origin = %s AND t.thread_key = %s AND t.verdict = 'kept'",
            (origin, ref),
        ).fetchall()
        forget_flow_words(conn, [source_id], threads)
    else:
        forget_closed(conn, source_id, keep_known=True)
    conn.execute(
        "UPDATE cmap.source SET read_notes = COALESCE(read_notes, '{}'::jsonb) "
        "|| jsonb_build_object(%s::text, now()) WHERE id = %s",
        (MARK, source_id),
    )
    return "finished"


def handle_finish_closing(job: dict[str, Any]) -> None:
    """Count, and with ``act`` finish, the documents of one payload."""
    payload = job.get("payload") or {}
    act = payload.get("act") is True
    if act and payload.get("withdrawn_since"):
        # First, as in the process pass: steps that the rebuilt conversation still
        # says move to it, word for word and without a model, and are kept.
        while follow_rebuilt_conversations():
            pass
    with get_pool().connection() as conn:
        found = _find(conn, payload)
        taken = found[:PER_RUN] if act else found
        report: dict[str, Any] = {"documents": len(found), "rows": count(conn, taken)}
        conn.commit()
        if act:
            outcomes = {"finished": 0, "open": 0, "busy": 0}
            done: set[str] = set()
            for source_id, _ in taken:
                try:
                    outcome = finish(conn, source_id)
                    conn.commit()
                    done.add(source_id)
                except psycopg.errors.LockNotAvailable:
                    conn.rollback()
                    outcome = "busy"  # not marked, so a later run takes it
                outcomes[outcome] += 1
            left = len(found) - outcomes["finished"] - outcomes["open"]
            report |= {"outcomes": outcomes, "left": left}
            # A run that finished nothing met only locks; it does not repeat itself.
            if payload.get("until_done") is True and left and outcomes["finished"]:
                rest = dict(payload)
                if payload.get("source_ids"):
                    rest["source_ids"] = [i for i, _ in found if i not in done]
                insert_job(conn, KIND, rest)
        conn.execute(
            "UPDATE cmap.job SET payload = payload || %s::jsonb WHERE id = %s",
            (Json({"report": report}), job["id"]),
        )
        conn.commit()
