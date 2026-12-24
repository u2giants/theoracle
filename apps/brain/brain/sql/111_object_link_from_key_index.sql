-- An item trace then follows each order line and production without its scope.
CREATE INDEX CONCURRENTLY IF NOT EXISTS process_object_link_from_key_idx
  ON cmap.process_object_link (from_type, from_key)
  WHERE retracted_at IS NULL;
