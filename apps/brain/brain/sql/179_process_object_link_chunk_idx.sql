-- #2586: deleting a passage looks up its object links (chunk_id, ON DELETE
-- CASCADE). Without this each deleted passage scanned the table: 25 ms warm,
-- about 4.7 minutes for a workbook of 11,239 passages, under the name lock.
CREATE INDEX CONCURRENTLY IF NOT EXISTS process_object_link_chunk_idx
  ON cmap.process_object_link (chunk_id);
