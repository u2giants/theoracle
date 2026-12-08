-- #1074: speed up cmap.chunk delete/replacement cascades into cmap.process_event.
CREATE INDEX IF NOT EXISTS process_event_chunk_idx
  ON cmap.process_event (chunk_id);
