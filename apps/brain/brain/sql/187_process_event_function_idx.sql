-- #2764: each decision looks up the last 20 events of its department before its
-- date. Without this the lookup walked all events by time (about 90 ms each).
CREATE INDEX CONCURRENTLY IF NOT EXISTS process_event_function_idx
  ON cmap.process_event (function_id, occurred_at DESC) WHERE retracted_at IS NULL;
