-- #768 Phase 5 (Steps 5.1 / 5.2): hybrid lexical + vector retrieval and the
-- answer retrieval trace. Idempotent: safe to run at every brain start.

-- Step 5.1: lexical arms. 'english' for normal words, 'simple' (no stemming,
-- no stopwords) for SKU / PO / licensor codes and CJK text.
ALTER TABLE cmap.chunk ADD COLUMN IF NOT EXISTS fts_en tsvector
  GENERATED ALWAYS AS (to_tsvector('english', text)) STORED;
CREATE INDEX IF NOT EXISTS chunk_fts_en_idx ON cmap.chunk USING gin (fts_en);

ALTER TABLE cmap.chunk ADD COLUMN IF NOT EXISTS fts_simple tsvector
  GENERATED ALWAYS AS (to_tsvector('simple', text)) STORED;
CREATE INDEX IF NOT EXISTS chunk_fts_simple_idx ON cmap.chunk USING gin (fts_simple);

ALTER TABLE cmap.entity ADD COLUMN IF NOT EXISTS fts_simple tsvector
  GENERATED ALWAYS AS (
    to_tsvector('simple', canonical_name || ' ' || coalesce(description, ''))
  ) STORED;
CREATE INDEX IF NOT EXISTS entity_fts_simple_idx ON cmap.entity USING gin (fts_simple);

-- Step 5.2: one row per answered question. Holds ids, titles and counts only,
-- never the question or answer text (question_hash is a sha256).
CREATE TABLE IF NOT EXISTS cmap.answer_trace (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  created_at timestamptz NOT NULL DEFAULT now(),
  surface text NOT NULL CHECK (surface IN ('web', 'teams', 'mcp', 'eval')),
  employee_id uuid,
  question_hash text NOT NULL,
  mode_used text NOT NULL,
  lens text,
  functions_consulted jsonb NOT NULL DEFAULT '[]'::jsonb,
  constitution_version int,
  strategies_fired text[] NOT NULL DEFAULT '{}',
  candidates_retrieved jsonb NOT NULL DEFAULT '[]'::jsonb,
  items_kept_in_budget jsonb NOT NULL DEFAULT '[]'::jsonb,
  items_dropped_by_budget jsonb NOT NULL DEFAULT '[]'::jsonb,
  context_tokens int NOT NULL DEFAULT 0,
  supported_share real,
  latency_ms int NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS answer_trace_created_idx ON cmap.answer_trace (created_at DESC);
-- Every source the trace names, so the shared forgetting helper
-- (brain/intake/retract.py) can delete traces of a retracted source.
ALTER TABLE cmap.answer_trace ADD COLUMN IF NOT EXISTS source_ids uuid[] NOT NULL DEFAULT '{}';
CREATE INDEX IF NOT EXISTS answer_trace_source_ids_idx ON cmap.answer_trace USING gin (source_ids);

-- Early global traces stored mapped text without provenance. Their originating
-- findings cannot be reconstructed. Current report and point items carry source_ids.
DELETE FROM cmap.answer_trace
WHERE mode_used = 'global' AND source_ids = '{}' AND EXISTS (
    SELECT 1 FROM jsonb_array_elements(candidates_retrieved) item
    WHERE item->>'kind' IN ('point', 'report') AND NOT (item ? 'source_ids')
);
