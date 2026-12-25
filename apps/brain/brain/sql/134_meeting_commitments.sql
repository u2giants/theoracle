-- What people agreed to do on a Teams call (#520 I7). Idempotent.
CREATE TABLE IF NOT EXISTS cmap.commitment (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  source_id uuid NOT NULL REFERENCES cmap.source (id) ON DELETE CASCADE,
  owner_name text NOT NULL DEFAULT '',
  owner_entity_id uuid REFERENCES cmap.entity (id) ON DELETE SET NULL,
  what text NOT NULL,
  due_on date,
  quote text NOT NULL,                      -- never shown to users
  said_on date NOT NULL,
  -- Open while this is empty, so deleting the closing call opens it again.
  closed_source_id uuid REFERENCES cmap.source (id) ON DELETE SET NULL,
  outcome text CHECK (outcome IN ('done', 'dropped')),
  closed_quote text,                        -- never shown to users
  closed_on date,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX IF NOT EXISTS commitment_source_idx ON cmap.commitment (source_id);
CREATE INDEX IF NOT EXISTS commitment_closed_source_idx ON cmap.commitment (closed_source_id);
CREATE INDEX IF NOT EXISTS commitment_owner_idx ON cmap.commitment (owner_entity_id);
ALTER TABLE cmap.transcript_candidate ADD COLUMN IF NOT EXISTS todos_read_at timestamptz;
