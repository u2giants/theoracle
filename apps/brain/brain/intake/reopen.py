"""Reopen a thread's gate decision when its messages change (#768 B3).

A late reply, edit or removal changes the thread's input digest. A dropped
thread then goes back to 'pending' so the newest eligible decision wins; a
kept thread stays kept (ingest versions it), so a classifier never withdraws
evidence on its own. The gate saves a verdict only for the digest it judged
(compare-and-set), so a stale classifier result cannot publish.
"""

from __future__ import annotations

from typing import Any

DIGEST_SQL = """
SELECT md5(jsonb_build_array(
  (SELECT regexp_replace(lower(title), '^((re|fw|fwd) *: *)+', '')
   FROM cmap.intake_thread WHERE origin = %(origin)s AND thread_key = %(key)s),
  COALESCE(jsonb_agg(
    jsonb_build_array(external_id, content_hash, author_ref,
                      CASE WHEN origin = 'email' THEN md5((raw->'body')::text) END)
    ORDER BY sent_at NULLS LAST, id), '[]'::jsonb))::text)
FROM cmap.intake_item
WHERE origin = %(origin)s AND thread_key = %(key)s
  AND drop_reason IS NULL AND retracted_at IS NULL
"""

REOPEN_SQL = (
    "WITH d AS (" + DIGEST_SQL + ") "
    "UPDATE cmap.intake_thread t SET "
    "verdict = CASE WHEN t.verdict = 'dropped' "
    "THEN 'pending' ELSE t.verdict END, "
    "input_digest = d.md5, updated_at = now() "
    "FROM d WHERE t.origin = %(origin)s AND t.thread_key = %(key)s "
    "AND t.input_digest IS DISTINCT FROM d.md5 "
    # A RETURNING subquery reads the pre-update snapshot: the old verdict.
    "RETURNING (SELECT verdict FROM cmap.intake_thread o "
    "WHERE o.origin = t.origin AND o.thread_key = t.thread_key) AS old, t.verdict"
)


def reopen_on_change(cur: Any, origin: str, key: str) -> bool:
    """Record the thread's digest; True when a dropped thread was reopened.

    The digest covers what the gate reads: the title (without RE:/FW:), and each
    live message's text, sender and place in time. A dropped thread without a
    digest is judged again: nothing records which messages its drop saw.
    """
    row = cur.execute(REOPEN_SQL, {"origin": origin, "key": key}).fetchone()
    return bool(row and row[0] == "dropped" and row[1] == "pending")
