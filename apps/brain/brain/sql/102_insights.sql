-- #520 I1/I2: computed bottlenecks, single points of failure and company
-- patterns. Derived rows: recounted daily, never edited by hand. Idempotent.
CREATE TABLE IF NOT EXISTS cmap.insight (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  -- Stable across recounts, so an insight can be followed over time.
  key text NOT NULL UNIQUE,
  kind text NOT NULL CHECK (kind IN ('key_person', 'approval_chokepoint',
    'system_dependence', 'handoff_hot_spot', 'undocumented_practice',
    'policy_practice_gap', 'company_pattern')),
  title text NOT NULL CHECK (btrim(title) <> ''),
  detail text NOT NULL DEFAULT '',
  score double precision NOT NULL,
  -- {"flows": [{"id", "title", "steps": [n]}], "members": [{"id", "name", "function"}]}
  evidence jsonb NOT NULL DEFAULT '{}'::jsonb,
  source_ids uuid[] NOT NULL CHECK (cardinality(source_ids) > 0),
  entity_ids uuid[] NOT NULL DEFAULT '{}',
  function_ids uuid[] NOT NULL DEFAULT '{}',
  graph_version integer,
  first_seen_at timestamptz NOT NULL DEFAULT now(),
  last_seen_at timestamptz NOT NULL DEFAULT now(),
  -- Set when a recount no longer finds it.
  resolved_at timestamptz
);
CREATE INDEX IF NOT EXISTS insight_current_idx
  ON cmap.insight (score DESC) WHERE resolved_at IS NULL;
