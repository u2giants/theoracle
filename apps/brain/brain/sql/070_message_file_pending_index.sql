-- #768 B3: the file sweep's pending scan timed out on a full intake_item scan.
CREATE INDEX IF NOT EXISTS intake_item_files_pending_idx
  ON cmap.intake_item (sent_at DESC NULLS LAST)
  WHERE files_scanned_at IS NULL AND retracted_at IS NULL
    AND origin IN ('email', 'teams_chat');
