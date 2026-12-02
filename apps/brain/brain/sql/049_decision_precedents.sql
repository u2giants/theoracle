-- Decision, approval & exception precedent ledger (#768 Step 4.1). Idempotent;
-- every file in brain/sql is re-applied on each migrate.
--
-- One row per decision, approval, exception or override found in a source,
-- with a verbatim quote and the exact (chunk_id, source_id) it came from.
-- context_snapshot holds only state known at decided_at; anything missing is
-- marked "unknown_at_decision_time", never filled from later state.

-- Composite provenance (shared with Step 2.3's 047): a record names a chunk
-- AND the source it belongs to, so a mismatched pair can never be stored.
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint
                 WHERE conrelid = 'cmap.chunk'::regclass
                   AND conname = 'chunk_id_source_unique') THEN
    ALTER TABLE cmap.chunk ADD CONSTRAINT chunk_id_source_unique UNIQUE (id, source_id);
  END IF;
END $$;

CREATE TABLE IF NOT EXISTS cmap.decision_record (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  kind text NOT NULL CHECK (kind IN ('decision','approval','exception','override')),
  title text NOT NULL,
  summary text NOT NULL,
  subject_entity_id uuid REFERENCES cmap.entity(id) ON DELETE SET NULL,
  policy_source_id uuid REFERENCES cmap.source(id) ON DELETE SET NULL,
  policy_chunk_id uuid REFERENCES cmap.chunk(id) ON DELETE SET NULL,
  decider_role_entity_id uuid REFERENCES cmap.entity(id) ON DELETE SET NULL,
  decider_person_entity_id uuid REFERENCES cmap.entity(id) ON DELETE SET NULL,
  function_id uuid REFERENCES cmap.function(id) ON DELETE SET NULL,
  condition_text text,
  rationale_text text,
  outcome_text text,
  lifecycle_state text NOT NULL DEFAULT 'active'
    CHECK (lifecycle_state IN ('active','superseded','reverted')),
  superseded_by uuid REFERENCES cmap.decision_record(id) ON DELETE SET NULL,
  decided_at timestamptz,
  decided_at_precision text NOT NULL DEFAULT 'date_only'
    CHECK (decided_at_precision IN ('timestamp','date_only')),
  source_id uuid NOT NULL,
  chunk_id uuid NOT NULL,
  quote text NOT NULL CHECK (btrim(quote) <> ''),
  confidence real NOT NULL CHECK (confidence BETWEEN 0 AND 1),
  authority_tier text NOT NULL DEFAULT 'standard'
    CHECK (authority_tier IN ('authoritative','standard')),
  context_snapshot jsonb NOT NULL DEFAULT '{}'::jsonb,
  snapshot_timing text NOT NULL DEFAULT 'post_hoc_backfill'
    CHECK (snapshot_timing IN ('at_decision_time','contemporaneous_export','post_hoc_backfill')),
  observed_at timestamptz NOT NULL DEFAULT now(),
  retracted_at timestamptz,
  embedding vector(1024),
  created_at timestamptz NOT NULL DEFAULT now(),
  -- Idempotency key for the extractor: one run per (chunk, prompt).
  prompt_hash text NOT NULL DEFAULT '',
  FOREIGN KEY (chunk_id, source_id) REFERENCES cmap.chunk(id, source_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS decision_record_embedding_idx
  ON cmap.decision_record USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS decision_record_function_state_idx
  ON cmap.decision_record (function_id, lifecycle_state);
CREATE INDEX IF NOT EXISTS decision_record_source_idx
  ON cmap.decision_record (source_id);
CREATE INDEX IF NOT EXISTS decision_record_chunk_prompt_idx
  ON cmap.decision_record (chunk_id, prompt_hash);

-- Allow the extractor to record its per-chunk run in cmap.extraction, so a
-- chunk with zero decisions is not re-asked (idempotent per chunk+prompt).
DO $$
DECLARE
  stages text;
BEGIN
  SELECT pg_get_constraintdef(oid) INTO stages FROM pg_constraint
  WHERE conrelid = 'cmap.extraction'::regclass AND conname = 'extraction_stage_check';
  IF stages IS NOT NULL AND position('''decision''' IN stages) = 0 THEN
    EXECUTE 'ALTER TABLE cmap.extraction DROP CONSTRAINT extraction_stage_check';
    EXECUTE 'ALTER TABLE cmap.extraction ADD CONSTRAINT extraction_stage_check '
      || replace(stages, '])', ', ''decision''::text])');
  END IF;
END $$;

-- Accountable-role hint (048) now also counts the roles that decided.
CREATE OR REPLACE VIEW cmap.accountable_role_v AS
WITH step_roles AS (
  SELECT pf.function_id,
         COALESCE(fs.performer_role_entity_id, prm.role_entity_id) AS role_entity_id
  FROM cmap.flow_step fs
  JOIN cmap.process_flow pf ON pf.id = fs.flow_id
  LEFT JOIN cmap.person_role_map prm ON prm.person_entity_id = fs.performer_entity_id
  WHERE pf.function_id IS NOT NULL
  UNION ALL
  SELECT d.function_id, d.decider_role_entity_id
  FROM cmap.decision_record d
  WHERE d.function_id IS NOT NULL AND d.lifecycle_state = 'active'
    AND d.retracted_at IS NULL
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
