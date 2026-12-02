-- #768 Step 9.1: conformance rules and per-slice process reality snapshots.
-- Authored only after the Phase 9 gate was met on live order history
-- (popcre/shared-db#7378, PR #860). Idempotent.
CREATE TABLE IF NOT EXISTS cmap.conformance_rule (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL UNIQUE,
  function_id uuid REFERENCES cmap.function(id) ON DELETE SET NULL,
  object_type text NOT NULL CHECK (object_type IN ('order','sku','sample','task',
    'licensor_submission','customer','vendor','order_line','shipment','other')),
  rule_kind text NOT NULL CHECK (rule_kind IN ('precedence','response','absence_after',
    'max_duration','forbidden_actor_pair','attribute_threshold','allowed_role')),
  activity_a text NOT NULL,
  activity_b text,
  max_hours real,
  filter_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  source_id uuid REFERENCES cmap.source(id) ON DELETE SET NULL,
  rationale text NOT NULL DEFAULT '',
  active boolean NOT NULL DEFAULT true,
  updated_at timestamptz NOT NULL DEFAULT now(),
  CHECK ((rule_kind IN ('precedence','response','absence_after','forbidden_actor_pair')
          AND activity_b IS NOT NULL)
      OR (rule_kind = 'max_duration' AND activity_b IS NOT NULL
          AND max_hours IS NOT NULL AND max_hours > 0)
      OR (rule_kind IN ('attribute_threshold','allowed_role')))
);

CREATE TABLE IF NOT EXISTS cmap.process_reality_snapshot (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  object_type text NOT NULL CHECK (object_type IN ('order','sku','sample','task',
    'licensor_submission','customer','vendor','order_line','shipment','other')),
  function_id uuid REFERENCES cmap.function(id) ON DELETE SET NULL,
  window_days int NOT NULL DEFAULT 90,
  qualifying_case_count int NOT NULL DEFAULT 0,
  excluded_unknown_count int NOT NULL DEFAULT 0,
  coverage_qualified boolean NOT NULL DEFAULT false,
  case_count int NOT NULL DEFAULT 0,
  variant_count int NOT NULL DEFAULT 0,
  top_variants jsonb NOT NULL DEFAULT '[]'::jsonb,
  dfg_edges jsonb NOT NULL DEFAULT '[]'::jsonb,
  rework_loops jsonb NOT NULL DEFAULT '[]'::jsonb,
  violations jsonb NOT NULL DEFAULT '[]'::jsonb,
  invalidated_at timestamptz,
  computed_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE cmap.process_reality_snapshot
  ADD COLUMN IF NOT EXISTS replay_manifest jsonb NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE cmap.process_reality_snapshot
  ADD COLUMN IF NOT EXISTS coverage_regressed boolean NOT NULL DEFAULT false;
ALTER TABLE cmap.process_reality_snapshot
  ADD COLUMN IF NOT EXISTS input_case_hash text NOT NULL DEFAULT '';
ALTER TABLE cmap.process_reality_snapshot
  ADD COLUMN IF NOT EXISTS input_event_max timestamptz;
ALTER TABLE cmap.process_reality_snapshot
  ADD COLUMN IF NOT EXISTS rule_outcomes jsonb NOT NULL DEFAULT '[]'::jsonb;
CREATE INDEX IF NOT EXISTS process_reality_snapshot_slice_idx
  ON cmap.process_reality_snapshot (object_type, function_id, computed_at DESC);
