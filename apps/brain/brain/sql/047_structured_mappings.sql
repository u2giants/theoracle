-- plan_context_layer_and_messy_stream_brain.md Step 2.2: configurable
-- CSV/XLSX structured-to-graph mappings. Idempotent. Step 2.3 appends its
-- object-centric event log tables to this same file.
CREATE TABLE IF NOT EXISTS cmap.structured_mapping (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL UNIQUE,
  match_filename_pattern text NOT NULL,
  entity_type_col text,
  primary_entity_type text NOT NULL,
  key_col text NOT NULL,
  column_map jsonb NOT NULL DEFAULT '{}'::jsonb,
  function_id uuid REFERENCES cmap.function(id) ON DELETE SET NULL,
  active boolean NOT NULL DEFAULT true,
  updated_at timestamptz NOT NULL DEFAULT now()
);
