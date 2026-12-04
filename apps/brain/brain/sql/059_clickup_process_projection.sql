-- Private historical observation receipts; the application projects these
-- alongside the underlying ClickUp rows. Missing receipts mean unknown.
CREATE TABLE IF NOT EXISTS cmap.clickup_process_capture (
  task_id text PRIMARY KEY,
  complete boolean,
  context jsonb,
  source_id uuid REFERENCES cmap.source(id) ON DELETE SET NULL,
  suppressed boolean NOT NULL DEFAULT false
);
ALTER TABLE cmap.clickup_process_capture ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON cmap.clickup_process_capture FROM PUBLIC;

-- A source registered for this task is a database-held evidence transcript,
-- separate from periodically reassembled ClickUp conversation sources.
CREATE UNIQUE INDEX IF NOT EXISTS clickup_process_capture_source_idx
  ON cmap.clickup_process_capture (source_id) WHERE source_id IS NOT NULL;
