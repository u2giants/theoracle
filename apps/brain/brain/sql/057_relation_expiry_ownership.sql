-- Keep the origin of a derived end date even when the successor is deleted
-- and its foreign key is cleared. End dates without a successor are curated
-- unless the resolver has explicitly marked them as derived.
ALTER TABLE cmap.relation
  ADD COLUMN IF NOT EXISTS expiry_managed boolean NOT NULL DEFAULT false;

UPDATE cmap.relation SET expiry_managed = true
WHERE superseded_by_relation_id IS NOT NULL AND NOT expiry_managed;

CREATE INDEX IF NOT EXISTS relation_inactive_chunk_idx ON cmap.relation (chunk_id)
  WHERE valid_to IS NOT NULL OR retracted_at IS NOT NULL;
