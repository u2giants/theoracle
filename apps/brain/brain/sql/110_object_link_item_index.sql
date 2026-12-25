-- An item trace starts from the item number, whatever the case it is typed in.
CREATE INDEX CONCURRENTLY IF NOT EXISTS process_object_link_item_idx
  ON cmap.process_object_link (to_type, upper(to_key))
  WHERE retracted_at IS NULL;
