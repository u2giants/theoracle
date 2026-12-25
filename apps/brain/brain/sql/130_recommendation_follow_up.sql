-- #520 I3: what was decided about a recommendation, and whether it worked. Idempotent.
ALTER TABLE cmap.recommendation
  ADD COLUMN IF NOT EXISTS insight_id uuid REFERENCES cmap.insight(id) ON DELETE SET NULL,
  -- The sources of the finding it came from, plus those of later repeats.
  ADD COLUMN IF NOT EXISTS source_ids uuid[] NOT NULL DEFAULT '{}',
  -- Set when another recommendation already covers the same weak point.
  ADD COLUMN IF NOT EXISTS merged_into uuid REFERENCES cmap.recommendation(id) ON DELETE SET NULL,
  ADD COLUMN IF NOT EXISTS owner text,
  ADD COLUMN IF NOT EXISTS target_date date,
  ADD COLUMN IF NOT EXISTS decision_note text,
  ADD COLUMN IF NOT EXISTS decided_by uuid,
  ADD COLUMN IF NOT EXISTS decided_at timestamptz,
  ADD COLUMN IF NOT EXISTS implemented_at timestamptz;

CREATE UNIQUE INDEX IF NOT EXISTS recommendation_insight_uniq
  ON cmap.recommendation (insight_id) WHERE insight_id IS NOT NULL AND merged_into IS NULL;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid = 'cmap.recommendation'::regclass
      AND conname = 'recommendation_status_check'
      AND pg_get_constraintdef(oid) LIKE '%implemented%'
  ) THEN
    ALTER TABLE cmap.recommendation DROP CONSTRAINT IF EXISTS recommendation_status_check;
    ALTER TABLE cmap.recommendation ADD CONSTRAINT recommendation_status_check CHECK (
      status IN ('proposed', 'accepted', 'rejected', 'running', 'implemented', 'measured'));
  END IF;
END $$;

CREATE TABLE IF NOT EXISTS cmap.recommendation_event (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  recommendation_id uuid NOT NULL REFERENCES cmap.recommendation(id) ON DELETE CASCADE,
  status text NOT NULL,
  note text,
  changed_by uuid,               -- null when Oracle's own check changed it
  changed_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS recommendation_event_idx
  ON cmap.recommendation_event (recommendation_id, changed_at);

CREATE TABLE IF NOT EXISTS cmap.recommendation_check (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  recommendation_id uuid NOT NULL REFERENCES cmap.recommendation(id) ON DELETE CASCADE,
  after_days integer NOT NULL CHECK (after_days > 0),
  due_at timestamptz NOT NULL,
  checked_at timestamptz,
  verdict text CHECK (verdict IN ('better', 'same', 'worse', 'unknown')),
  summary text,
  -- What was compared: {"evidence": {"before", "after"}}
  measured jsonb,
  UNIQUE (recommendation_id, after_days)
);
CREATE INDEX IF NOT EXISTS recommendation_check_due_idx
  ON cmap.recommendation_check (due_at) WHERE checked_at IS NULL;
