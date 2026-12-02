-- Role lifting and authority rules (#768 Phase 3). Idempotent; every file in
-- brain/sql is re-applied on each migrate, so Steps 3.2 and 3.3 append their
-- DDL to this same file below the Step 3.1 section.

-- ---------------------------------------------------------------- Step 3.1
-- Automatic Person-to-Role lifting. One row per Person entity: the canonical
-- Role entity it maps to, from the directory (wins), consistent extracted
-- PERFORMS/OWNS edges, or an admin override (never overwritten by a re-lift).
CREATE TABLE IF NOT EXISTS cmap.person_role_map (
  person_entity_id uuid PRIMARY KEY REFERENCES cmap.entity(id) ON DELETE CASCADE,
  role_entity_id uuid NOT NULL REFERENCES cmap.entity(id) ON DELETE CASCADE,
  origin text NOT NULL CHECK (origin IN ('directory', 'extracted', 'admin')),
  confidence real NOT NULL DEFAULT 1.0,
  updated_at timestamptz NOT NULL DEFAULT now()
);

-- Prior role for change detection (Step 8.1 role_change_gap_trigger).
ALTER TABLE cmap.person_role_map
  ADD COLUMN IF NOT EXISTS previous_role_entity_id uuid REFERENCES cmap.entity(id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS role_changed_at timestamptz;

CREATE INDEX IF NOT EXISTS person_role_map_role_idx
  ON cmap.person_role_map (role_entity_id);

-- A flow step names the durable role that performs it, and keeps the people
-- actually seen doing it. performer_entity_id stays for backward compatibility.
ALTER TABLE cmap.flow_step
  ADD COLUMN IF NOT EXISTS performer_role_entity_id uuid REFERENCES cmap.entity(id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS observed_person_entity_ids uuid[] NOT NULL DEFAULT '{}';

CREATE INDEX IF NOT EXISTS flow_step_performer_role_idx
  ON cmap.flow_step (performer_role_entity_id);

-- Zero-LLM accountable-role routing hint (#520 F3), per function: the most
-- frequent role performing that function's flow steps. A step with only a
-- Person performer counts through person_role_map. Not an authority.
-- Step 4.1 (049) re-creates this view adding decision_record.decider_role_entity_id
-- once that table exists (guarded there with to_regclass).
CREATE OR REPLACE VIEW cmap.accountable_role_v AS
WITH step_roles AS (
  SELECT pf.function_id,
         COALESCE(fs.performer_role_entity_id, prm.role_entity_id) AS role_entity_id
  FROM cmap.flow_step fs
  JOIN cmap.process_flow pf ON pf.id = fs.flow_id
  LEFT JOIN cmap.person_role_map prm ON prm.person_entity_id = fs.performer_entity_id
  WHERE pf.function_id IS NOT NULL
),
counted AS (
  SELECT sr.function_id, sr.role_entity_id, count(*) AS step_count
  FROM step_roles sr
  WHERE sr.role_entity_id IS NOT NULL
  GROUP BY sr.function_id, sr.role_entity_id
),
ranked AS (
  SELECT c.function_id, c.role_entity_id, e.canonical_name AS role_name, c.step_count,
         row_number() OVER (
           PARTITION BY c.function_id
           ORDER BY c.step_count DESC, e.canonical_name, c.role_entity_id
         ) AS rn
  FROM counted c
  JOIN cmap.entity e ON e.id = c.role_entity_id
)
SELECT function_id, role_entity_id, role_name, step_count
FROM ranked
WHERE rn = 1;

-- ---------------------------------------------------------------- Step 3.2
-- Concept-level authority rules: for a function, entity type or concept, the
-- source origin / system / source role the company treats as the system of
-- record. Matching evidence gets weight_multiplier on top of 043 scoring.
CREATE TABLE IF NOT EXISTS cmap.authority_rule (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  scope_kind text NOT NULL CHECK (scope_kind IN ('function', 'entity_type', 'concept')),
  scope_key text NOT NULL,
  authoritative_origin text,
  authoritative_system text,
  authoritative_role text,
  weight_multiplier real NOT NULL DEFAULT 4.0
    CHECK (weight_multiplier BETWEEN 1.0 AND 20.0),
  rationale text NOT NULL DEFAULT '',
  active boolean NOT NULL DEFAULT true,
  updated_by uuid,
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (scope_kind, scope_key)
);

-- Process-flow lifecycle: deprecated / superseded flows leave current answers.
ALTER TABLE cmap.process_flow
  ADD COLUMN IF NOT EXISTS lifecycle_state text NOT NULL DEFAULT 'active'
    CHECK (lifecycle_state IN ('active', 'provisional', 'deprecated', 'superseded'));
-- ---------------------------------------------------------------- Step 3.3
-- Deterministic bi-temporal relation expiry. retracted_at is independent of
-- relation.status, which 028 reinstalls on every migrate.
ALTER TABLE cmap.relation
  ADD COLUMN IF NOT EXISTS observed_at timestamptz NOT NULL DEFAULT now(),
  ADD COLUMN IF NOT EXISTS valid_from date,
  ADD COLUMN IF NOT EXISTS valid_to date,
  ADD COLUMN IF NOT EXISTS superseded_by_relation_id uuid REFERENCES cmap.relation(id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS retracted_at timestamptz;

CREATE INDEX IF NOT EXISTS relation_active_idx
  ON cmap.relation (rel_type) WHERE valid_to IS NULL AND retracted_at IS NULL;

-- Per-predicate cardinality, admin-editable. Pre-coding audit (2026-12-02,
-- production): every rel_type in use has subjects with several current
-- targets (e.g. PART_OF 66 of 572 subjects, OWNS 17 of 53) and no single-owner
-- or reporting predicate exists yet, so all are seeded non_exclusive; a type
-- marked exclusive_per_subject later is expired deterministically by resolve
-- and project.
CREATE TABLE IF NOT EXISTS cmap.relation_cardinality (
  rel_type text PRIMARY KEY,
  cardinality text NOT NULL
    CHECK (cardinality IN ('non_exclusive', 'exclusive_per_subject', 'exclusive_per_pair')),
  updated_at timestamptz NOT NULL DEFAULT now()
);

INSERT INTO cmap.relation_cardinality (rel_type, cardinality)
SELECT t, 'non_exclusive' FROM unnest(ARRAY[
  'PERFORMS', 'OWNS', 'PART_OF', 'DEPENDS_ON', 'USES', 'PRODUCES', 'APPLIES_TO',
  'EXCEPT_WHEN', 'CAUSES', 'BLOCKED_BY', 'CONTRADICTS', 'MENTIONS',
  'HANDS_OFF_TO', 'PRECEDES'
]) AS t
ON CONFLICT (rel_type) DO NOTHING;
