-- #768 B3: files on mail and Teams messages. One row per file seen on a
-- message; a file that could not be read safely stays as a visible gap.
CREATE TABLE IF NOT EXISTS cmap.message_file (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  origin text NOT NULL CHECK (origin IN ('email', 'teams_chat')),
  message_ref text NOT NULL,
  thread_key text NOT NULL,
  file_ref text NOT NULL,
  surface text NOT NULL,
  name_key text,
  sha256 text,
  status text NOT NULL CHECK (status IN ('ready', 'gap', 'withdrawn')),
  gap_reason text,
  source_id uuid REFERENCES cmap.source(id) ON DELETE SET NULL,
  revision_of uuid REFERENCES cmap.source(id) ON DELETE SET NULL,
  attempts int NOT NULL DEFAULT 1,
  first_seen_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (origin, message_ref, file_ref)
);

CREATE INDEX IF NOT EXISTS message_file_thread_name_idx
  ON cmap.message_file (origin, thread_key, name_key) WHERE status = 'ready';
CREATE INDEX IF NOT EXISTS message_file_source_idx
  ON cmap.message_file (source_id);

-- NULL = files on this message not yet captured (or a transient failure to retry).
ALTER TABLE cmap.intake_item ADD COLUMN IF NOT EXISTS files_scanned_at timestamptz;
