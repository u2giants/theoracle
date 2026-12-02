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

-- #768 Step 8.3 follow-up: indexes for the onboarding slice (/onboarding/slice/me).
-- Without them the slice scanned every account mention, every open question and
-- every collected message (about 7.6 s in production on 2026-12-02).
CREATE INDEX IF NOT EXISTS mention_chunk_idx ON cmap.mention (chunk_id);
CREATE INDEX IF NOT EXISTS intake_item_author_lower_idx
  ON cmap.intake_item (lower(author_ref)) WHERE author_ref IS NOT NULL;
CREATE INDEX IF NOT EXISTS open_question_target_employee_idx
  ON cmap.open_question (target_employee_id) WHERE state IN ('open', 'asked');
CREATE INDEX IF NOT EXISTS open_question_entity_ids_gin_idx
  ON cmap.open_question USING gin (entity_ids) WHERE state IN ('open', 'asked');

-- #768 Step 7.1: daily call and spend counter for the read-only MCP endpoint.
-- One shared MCP token serves several outside assistants, so this per-UTC-day
-- row is the only cost brake. Holds counts only, never question text.
CREATE TABLE IF NOT EXISTS cmap.mcp_usage (
  day date PRIMARY KEY,
  calls int NOT NULL DEFAULT 0,
  estimated_usd real NOT NULL DEFAULT 0
);
