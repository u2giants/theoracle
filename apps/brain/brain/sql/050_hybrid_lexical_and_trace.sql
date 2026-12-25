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

-- Step 5.5: department-scoped eval questions and approvers. Approver names
-- are entered at runtime (PUT /eval/approvers); this file seeds no rows.
ALTER TABLE cmap.eval_question ADD COLUMN IF NOT EXISTS function_id uuid REFERENCES cmap.function(id);
ALTER TABLE cmap.eval_question ADD COLUMN IF NOT EXISTS division text;
ALTER TABLE cmap.eval_question ADD COLUMN IF NOT EXISTS approved_by uuid;
ALTER TABLE cmap.eval_question ADD COLUMN IF NOT EXISTS draft_origin text
  CHECK (draft_origin IN ('manual', 'correction_note'));
ALTER TABLE cmap.eval_question ADD COLUMN IF NOT EXISTS draft_source_id uuid;
CREATE UNIQUE INDEX IF NOT EXISTS eval_question_draft_source_idx
  ON cmap.eval_question (draft_source_id) WHERE draft_source_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS cmap.eval_approver (
  function_id uuid NOT NULL REFERENCES cmap.function(id) ON DELETE CASCADE,
  division text,
  employee_id uuid NOT NULL,
  is_default boolean NOT NULL DEFAULT false,
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS eval_approver_scope_idx
  ON cmap.eval_approver (function_id, COALESCE(division, ''));
CREATE UNIQUE INDEX IF NOT EXISTS eval_approver_one_default_idx
  ON cmap.eval_approver (function_id) WHERE is_default;

-- Backfill: a question naming exactly one active department gets scoped.
-- The legacy array holds keys or display names (B1 seeds names).
UPDATE cmap.eval_question q SET function_id = f.id
FROM cmap.function f
WHERE f.active AND q.function_id IS NULL
  AND cardinality(q.function) = 1
  AND (f.key = q.function[1] OR lower(f.name) = lower(q.function[1]));

-- Owner ruling: department approvers replace owner-only approval. Every
-- approval with no recorded approver is reset (idempotent: approvals made
-- through the API always record approved_by).
ALTER TABLE cmap.eval_question ADD COLUMN IF NOT EXISTS legacy_approved_at timestamptz;
UPDATE cmap.eval_question SET legacy_approved_at = approved_at, approved_at = NULL
WHERE approved_at IS NOT NULL AND approved_by IS NULL;
