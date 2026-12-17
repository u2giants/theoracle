-- R1.4 and R1.7 of plan_oracle_evidence_refactor.md (#768). Idempotent.

-- R1.4: a person's correction of how the Oracle understood someone or an
-- exchange. It always carries a reason: inferred from evidence first, then
-- confirmed by the person in a word. The reason becomes a learned rule that
-- every later reading sees, and similar past cases are re-read and counted.
CREATE TABLE IF NOT EXISTS cmap.understanding_correction (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  target_kind text NOT NULL CHECK (target_kind IN ('party', 'exchange')),
  target_key text NOT NULL,                 -- party identity_key or exchange_reading id
  field text NOT NULL,                      -- role, side, organization, job_context, outcome, fit, asker_goal, why_this_person
  old_value text NOT NULL DEFAULT '',
  new_value text NOT NULL,
  reason text NOT NULL DEFAULT '',
  reason_status text NOT NULL DEFAULT 'inferred'
    CHECK (reason_status IN ('inferred', 'confirmed', 'given')),
  rule text NOT NULL DEFAULT '',            -- the general lesson, applied to every later reading
  corrected_by text NOT NULL DEFAULT '',
  similar_reread integer NOT NULL DEFAULT 0,
  similar_changed integer NOT NULL DEFAULT 0,
  active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(),
  applied_at timestamptz
);
CREATE INDEX IF NOT EXISTS understanding_correction_target_idx
  ON cmap.understanding_correction (target_kind, target_key);

-- A corrected profile is never overwritten by a later machine reading.
ALTER TABLE cmap.party DROP CONSTRAINT IF EXISTS party_role_basis_check;
ALTER TABLE cmap.party ADD CONSTRAINT party_role_basis_check CHECK (role_basis IN
  ('directory', 'evidence', 'directory+evidence', 'automated', 'unknown', 'corrected'));

-- R1.7: planned against actual time by product type and stage, with waits
-- seen in exchanges, and a proposed change with its reason. Input to C1.
CREATE TABLE IF NOT EXISTS cmap.stage_timing_finding (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  product_type text NOT NULL,               -- ClickUp folder (team / product line)
  stage text NOT NULL,                      -- ClickUp list or the role asked
  basis text NOT NULL CHECK (basis IN ('designflow_plan', 'task_due_dates', 'exchange_waits')),
  n integer NOT NULL,
  planned_days_median real,
  actual_days_median real,
  late_days_median real,
  late_days_p90 real,
  late_share real,
  pending integer NOT NULL DEFAULT 0,
  proposed_change text NOT NULL DEFAULT '',
  reason text NOT NULL DEFAULT '',
  evidence jsonb NOT NULL DEFAULT '{}'::jsonb,
  computed_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (product_type, stage, basis)
);
-- Re-runnable: widen the basis check on a table created before designflow_plan existed.
ALTER TABLE cmap.stage_timing_finding DROP CONSTRAINT IF EXISTS stage_timing_finding_basis_check;
ALTER TABLE cmap.stage_timing_finding ADD CONSTRAINT stage_timing_finding_basis_check
  CHECK (basis IN ('designflow_plan', 'task_due_dates', 'exchange_waits'));
