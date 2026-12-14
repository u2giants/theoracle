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
  (SELECT title FROM cmap.intake_thread WHERE origin = %(origin)s AND thread_key = %(key)s),
  COALESCE(jsonb_agg(
    jsonb_build_array(external_id, content_hash, author_ref,
                      raw->'from', raw->'sender', raw->'internetMessageHeaders')
    ORDER BY sent_at NULLS LAST, id
  ), '[]'::jsonb)
)::text)
FROM cmap.intake_item
WHERE origin = %(origin)s AND thread_key = %(key)s
  AND drop_reason IS NULL AND body_text <> '' AND retracted_at IS NULL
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

    A dropped thread without a digest is rechecked on its next refresh because
    there is no record of which inputs supported its decision.
    """
    row = cur.execute(REOPEN_SQL, {"origin": origin, "key": key}).fetchone()
    return bool(row and row[0] == "dropped" and row[1] == "pending")
