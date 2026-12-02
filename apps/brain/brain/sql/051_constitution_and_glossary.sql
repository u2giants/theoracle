-- #768 Step 6.1: Living Company Constitution and auto-discovered glossary.
-- Idempotent; re-applied on every brain start. Seeds NO row: the repository
-- is public, so the v1 constitution is drafted at runtime from the current
-- company-wide (level 2) community report by brain/constitution.py.

CREATE TABLE IF NOT EXISTS cmap.company_constitution (
  version int PRIMARY KEY,
  body_md text NOT NULL,
  token_count int NOT NULL CHECK (token_count > 0 AND token_count <= 1000),
  updated_by uuid,
  updated_at timestamptz NOT NULL DEFAULT now(),
  active boolean NOT NULL DEFAULT false
);
CREATE UNIQUE INDEX IF NOT EXISTS company_constitution_one_active_idx
  ON cmap.company_constitution (active) WHERE active = true;

CREATE TABLE IF NOT EXISTS cmap.business_term (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  term text NOT NULL,
  normalized_term text NOT NULL UNIQUE,
  definition text NOT NULL,
  aliases text[] NOT NULL DEFAULT '{}',
  owning_function_id uuid REFERENCES cmap.function(id) ON DELETE SET NULL,
  linked_metric_key text,
  status text NOT NULL DEFAULT 'proposed'
    CHECK (status IN ('proposed', 'canonical', 'deprecated')),
  version int NOT NULL DEFAULT 1,
  evidence_source_ids uuid[] NOT NULL DEFAULT '{}',
  updated_by uuid,
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS business_term_status_idx ON cmap.business_term (status);
