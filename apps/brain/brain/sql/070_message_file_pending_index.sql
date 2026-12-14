-- #768 B3: the file sweep's pending scan timed out on a full intake_item scan.
CREATE INDEX IF NOT EXISTS intake_item_files_pending_idx
  ON cmap.intake_item (sent_at DESC NULLS LAST)
  WHERE origin IN ('email', 'teams_chat') AND retracted_at IS NULL
    AND files_scanned_at IS NULL AND drop_reason IS DISTINCT FROM 'secret'
    AND ((origin = 'email' AND COALESCE(raw->>'hasAttachments', 'false') = 'true')
      OR (origin = 'teams_chat' AND (
            jsonb_array_length(COALESCE(raw->'attachments', '[]'::jsonb)) > 0
            OR COALESCE(raw->'body'->>'content', '') LIKE '%/hostedContents/%')));
