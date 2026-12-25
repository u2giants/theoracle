-- Teams calls handled before the private-talk check (Albert, Q115, 2026-12-24, #520).
-- A call an admin added by hand is hidden like the others and waits for the check.
-- It keeps its source until the check has judged it (brain/meetings/private.py).
WITH unchecked AS (
  UPDATE cmap.transcript_candidate t SET state = 'new', updated_at = now()
  FROM cmap.source s
  WHERE s.id = t.source_id AND s.retracted_at IS NULL
    AND t.state = 'ingested' AND t.private_share IS NULL
  RETURNING t.source_id
)
UPDATE cmap.source SET origin = 'teams_meeting'
WHERE origin IS NULL AND id IN (SELECT source_id FROM unchecked);

-- A summary written from the whole call goes; a call Oracle keeps gets a new one.
UPDATE cmap.transcript_candidate t SET summary = NULL, summary_error = NULL, summarized_at = NULL
WHERE t.summary IS NOT NULL AND (
  t.state <> 'ingested'
  OR t.summarized_at < (SELECT s.created_at FROM cmap.source s WHERE s.id = t.source_id)
);
