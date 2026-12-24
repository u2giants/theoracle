-- #520 J1: operational numbers. A read-only store: numbers come from data the
-- brain already holds or from an admin's file; nothing is written to any
-- business system. Idempotent.
CREATE TABLE IF NOT EXISTS cmap.metric_def (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  key text NOT NULL UNIQUE CHECK (key ~ '^[a-z0-9_]{3,80}$'),
  name text NOT NULL CHECK (btrim(name) <> ''),
  unit text NOT NULL CHECK (btrim(unit) <> ''),
  function_id uuid REFERENCES cmap.function(id) ON DELETE SET NULL,
  -- What is counted, from which date to which date, and what is left out.
  definition text NOT NULL CHECK (btrim(definition) <> ''),
  source_system text NOT NULL CHECK (btrim(source_system) <> ''),
  better text CHECK (better IN ('lower', 'higher')),
  -- The extracted Metric entity with the same name, when one exists.
  entity_id uuid REFERENCES cmap.entity(id) ON DELETE SET NULL,
  -- Set only when the numbers were read out of one stored source;
  -- intake/retract.py invalidates the metric when that source is withdrawn.
  source_id uuid REFERENCES cmap.source(id) ON DELETE SET NULL,
  invalidated_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS metric_def_source_idx ON cmap.metric_def (source_id);

CREATE TABLE IF NOT EXISTS cmap.metric_value (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  metric_id uuid NOT NULL REFERENCES cmap.metric_def(id) ON DELETE CASCADE,
  -- First day of the month the number describes.
  period date NOT NULL CHECK (extract(day FROM period) = 1),
  dims jsonb NOT NULL DEFAULT '{}'::jsonb,
  value double precision NOT NULL
    CHECK (value = value AND abs(value) < 'Infinity'::double precision),
  sample_size integer CHECK (sample_size > 0),
  loaded_at timestamptz NOT NULL DEFAULT now(),
  loaded_by uuid,
  UNIQUE (metric_id, period, dims)
);
