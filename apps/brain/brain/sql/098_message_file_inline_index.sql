-- #1545: mail whose only files are pictures pasted in its body. Keep the
-- predicate aligned with _PENDING_INLINE_SQL in brain/intake/message_files.py.
CREATE INDEX CONCURRENTLY IF NOT EXISTS intake_item_pending_inline_idx
  ON cmap.intake_item (sent_at DESC)
  WHERE origin = 'email' AND retracted_at IS NULL
    AND files_scanned_at IS NULL AND drop_reason IS DISTINCT FROM 'secret'
    AND sent_at >= '2026-12-24T00:00:00Z'::timestamptz
    AND COALESCE(raw->>'hasAttachments', 'false') <> 'true'
    AND COALESCE(raw->'body'->>'content', '') LIKE '%[cid:%';
