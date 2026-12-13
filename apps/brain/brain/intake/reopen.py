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
SELECT md5(jsonb_build_array(t.title, (
    SELECT jsonb_agg(jsonb_build_array(
        i.external_id, i.content_hash, i.author_ref, i.raw #> '{from,emailAddress,address}',
        i.raw #> '{sender,emailAddress,address}', i.raw->'internetMessageHeaders'
    ) ORDER BY i.sent_at NULLS LAST, i.id)
    FROM cmap.intake_item i
    WHERE i.origin = t.origin AND i.thread_key = t.thread_key
      AND i.drop_reason IS NULL AND i.body_text <> '' AND i.retracted_at IS NULL
))::text)
FROM cmap.intake_thread t
WHERE t.origin = %(origin)s AND t.thread_key = %(key)s
"""

REOPEN_SQL = (
    "WITH d AS (" + DIGEST_SQL + ") "
    "UPDATE cmap.intake_thread t SET "
    "verdict = CASE WHEN t.verdict = 'dropped' "
    "THEN 'pending' ELSE t.verdict END, "
    "input_digest = d.md5, updated_at = now() "
    "FROM d WHERE t.origin = %(origin)s AND t.thread_key = %(key)s "
    "AND t.input_digest IS DISTINCT FROM d.md5 "
    "RETURNING t.verdict"
)


def reopen_on_change(cur: Any, origin: str, key: str) -> bool:
    """Record the thread's digest; True when a dropped thread was reopened.

    An existing dropped thread with no digest is reconsidered when touched,
    since there is no baseline to prove its input is unchanged.
    """
    row = cur.execute(REOPEN_SQL, {"origin": origin, "key": key}).fetchone()
    return bool(row and row[0] == "pending")
