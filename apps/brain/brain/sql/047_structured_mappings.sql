-- plan_context_layer_and_messy_stream_brain.md Steps 2.2 and 2.3: configurable
-- CSV/XLSX structured-to-graph mappings (2.2) and the object-centric event
-- log, qualified object links and coverage ledger (2.3, OCEL 2.0). Idempotent.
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

-- ---------------------------------------------------------------- Step 2.3
ALTER TABLE cmap.structured_mapping
  ADD COLUMN IF NOT EXISTS event_col_map jsonb NOT NULL DEFAULT '{}'::jsonb;

-- Composite provenance: an event or link names a chunk AND the source it
-- belongs to, so a mismatched pair can never be stored.
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
                 WHERE conrelid = 'cmap.chunk'::regclass
                   AND conname = 'chunk_id_source_unique') THEN
    ALTER TABLE cmap.chunk ADD CONSTRAINT chunk_id_source_unique UNIQUE (id, source_id);
  END IF;
END $$;

-- One business object, keyed by a stable source namespace (scope_key).
CREATE TABLE IF NOT EXISTS cmap.process_object (
  scope_key text NOT NULL,
  object_type text NOT NULL CHECK (object_type IN ('order','sku','sample','task',
    'licensor_submission','customer','vendor','order_line','shipment','other')),
  object_key text NOT NULL CHECK (btrim(object_key) <> ''),
  PRIMARY KEY (scope_key, object_type, object_key)
);

-- No producer writes 'designflow' or 'decision_record' yet; those values are
-- added by the step that first writes them.
CREATE TABLE IF NOT EXISTS cmap.process_event (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  activity text NOT NULL,
  occurred_at timestamptz NOT NULL,
  occurred_at_lower timestamptz,
  occurred_at_upper timestamptz,
  actor_person_entity_id uuid REFERENCES cmap.entity(id) ON DELETE SET NULL,
  actor_role_entity_id uuid REFERENCES cmap.entity(id) ON DELETE SET NULL,
  function_id uuid REFERENCES cmap.function(id) ON DELETE SET NULL,
  origin text NOT NULL CHECK (origin IN ('clickup','csv_export')),
  scope_key text NOT NULL DEFAULT 'default',
  source_id uuid NOT NULL,
  chunk_id uuid NOT NULL,
  external_event_key text NOT NULL,
  attributes jsonb NOT NULL DEFAULT '{}'::jsonb,
  quote text NOT NULL CHECK (btrim(quote) <> ''),
  retracted_at timestamptz,
  observed_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (chunk_id, source_id) REFERENCES cmap.chunk(id, source_id) ON DELETE CASCADE,
  UNIQUE (origin, scope_key, external_event_key),
  CHECK (occurred_at_lower IS NULL OR occurred_at_upper IS NULL
         OR occurred_at_lower <= occurred_at_upper)
);
CREATE INDEX IF NOT EXISTS process_event_occurred_idx
  ON cmap.process_event (occurred_at DESC) WHERE retracted_at IS NULL;
CREATE INDEX IF NOT EXISTS process_event_source_idx ON cmap.process_event (source_id);

CREATE TABLE IF NOT EXISTS cmap.process_event_object (
  event_id uuid NOT NULL REFERENCES cmap.process_event(id) ON DELETE CASCADE,
  object_type text NOT NULL,
  scope_key text NOT NULL,
  object_key text NOT NULL,
  entity_id uuid REFERENCES cmap.entity(id) ON DELETE SET NULL,
  qualifier text NOT NULL DEFAULT 'subject',
  PRIMARY KEY (event_id, scope_key, object_type, object_key, qualifier),
  FOREIGN KEY (scope_key, object_type, object_key)
    REFERENCES cmap.process_object (scope_key, object_type, object_key)
);
CREATE INDEX IF NOT EXISTS process_event_object_lookup_idx
  ON cmap.process_event_object (object_type, object_key);

-- Directed, qualified object-to-object assertion. One row per supporting
-- source row and chunk: independent corroboration stays a separate row.
CREATE TABLE IF NOT EXISTS cmap.process_object_link (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  from_scope text NOT NULL, from_type text NOT NULL, from_key text NOT NULL,
  to_scope text NOT NULL, to_type text NOT NULL, to_key text NOT NULL,
  qualifier text NOT NULL, source_row_key text NOT NULL,
  quote text NOT NULL CHECK (btrim(quote) <> ''),
  source_id uuid NOT NULL, chunk_id uuid NOT NULL,
  valid_from timestamptz, valid_to timestamptz, retracted_at timestamptz,
  FOREIGN KEY (from_scope, from_type, from_key) REFERENCES cmap.process_object,
  FOREIGN KEY (to_scope, to_type, to_key) REFERENCES cmap.process_object,
  FOREIGN KEY (chunk_id, source_id) REFERENCES cmap.chunk(id, source_id) ON DELETE CASCADE,
  UNIQUE (from_scope, from_type, from_key, to_scope, to_type, to_key,
          qualifier, source_row_key, source_id, chunk_id),
  CHECK (valid_to IS NULL OR valid_from IS NULL OR valid_from <= valid_to)
);
CREATE INDEX IF NOT EXISTS process_object_link_from_idx
  ON cmap.process_object_link (from_scope, from_type, from_key) WHERE retracted_at IS NULL;
CREATE INDEX IF NOT EXISTS process_object_link_to_idx
  ON cmap.process_object_link (to_scope, to_type, to_key) WHERE retracted_at IS NULL;
CREATE INDEX IF NOT EXISTS process_object_link_source_idx
  ON cmap.process_object_link (source_id);

-- Per-case coverage ledger: what window of an object's history was observed
-- and how completely (Phase 9 gate input).
CREATE TABLE IF NOT EXISTS cmap.process_coverage (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  object_type text NOT NULL,
  scope_key text NOT NULL,
  object_key text NOT NULL,
  activity_family text NOT NULL,
  origin text NOT NULL,
  function_id uuid REFERENCES cmap.function(id) ON DELETE SET NULL,
  observed_from timestamptz NOT NULL,
  observed_to timestamptz NOT NULL,
  completeness_kind text NOT NULL CHECK (completeness_kind IN
    ('full_export','reconciled_history','prospective_poll','partial_snapshot')),
  assumptions jsonb NOT NULL DEFAULT '{}'::jsonb,
  updated_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (scope_key, object_type, object_key)
    REFERENCES cmap.process_object (scope_key, object_type, object_key),
  UNIQUE (scope_key, object_type, object_key, activity_family, origin),
  CHECK (observed_from <= observed_to)
);

-- #768 Step 2.3 data: order history from the shared company database
-- (popcre/shared-db#7378) writes origin 'order_history'.
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
                 WHERE conrelid = 'cmap.process_event'::regclass
                   AND conname = 'process_event_origin_check'
                   AND pg_get_constraintdef(oid) LIKE '%order_history%') THEN
    ALTER TABLE cmap.process_event DROP CONSTRAINT IF EXISTS process_event_origin_check;
    ALTER TABLE cmap.process_event ADD CONSTRAINT process_event_origin_check
      CHECK (origin IN ('clickup','csv_export','order_history'));
  END IF;
END $$;
