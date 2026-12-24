-- #1920: every ingest run blanks secret rows a collector may have re-filled.
-- Finding them read the whole table each time; this index holds only those rows.
CREATE INDEX CONCURRENTLY IF NOT EXISTS intake_item_secret_unblanked_idx
  ON cmap.intake_item (id)
  WHERE drop_reason = 'secret' AND (body_text <> '' OR raw <> '{}'::jsonb);
