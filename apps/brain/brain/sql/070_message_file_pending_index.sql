-- #768 B3: keep the predicate aligned with the pending message file sweep.
CREATE INDEX IF NOT EXISTS intake_item_pending_attachments_idx
  ON cmap.intake_item (sent_at DESC NULLS LAST)
  WHERE origin IN ('email', 'teams_chat') AND retracted_at IS NULL
    AND files_scanned_at IS NULL AND drop_reason IS DISTINCT FROM 'secret'
    AND ((origin = 'email' AND COALESCE(raw->>'hasAttachments', 'false') = 'true')
      OR (origin = 'teams_chat' AND (
            jsonb_array_length(COALESCE(raw->'attachments', '[]'::jsonb)) > 0
            OR COALESCE(raw->'body'->>'content', '') LIKE '%/hostedContents/%'
            OR COALESCE(raw->'body'->>'content', '') LIKE '%.sharepoint.com/%')));

-- Retire the broader index on existing installations.
DROP INDEX IF EXISTS cmap.intake_item_files_pending_idx;
