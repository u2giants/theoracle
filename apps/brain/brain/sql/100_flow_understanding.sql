-- #520 E5: what each stored flow really is.
-- The process pass merges every source's steps into one flow per Process
-- entity, so most stored flows are one job (a single sample request with
-- hundreds of steps) and the real processes carry one-item steps. The
-- consolidation pass (brain/flow_understanding.py) records whether a flow is a
-- repeatable process or a single case, and the process's own ordered steps.
-- cmap.flow_step stays as it was: it is the evidence. Idempotent.

ALTER TABLE cmap.process_flow
  ADD COLUMN IF NOT EXISTS scope text,
  ADD COLUMN IF NOT EXISTS scope_reason text,
  ADD COLUMN IF NOT EXISTS main_steps jsonb,        -- see build_main_steps
  ADD COLUMN IF NOT EXISTS main_trigger text,
  ADD COLUMN IF NOT EXISTS main_outcome text,
  ADD COLUMN IF NOT EXISTS understood_hash text,    -- prompt and input it was read from
  ADD COLUMN IF NOT EXISTS understood_version int,  -- flow version last looked at
  ADD COLUMN IF NOT EXISTS understood_at timestamptz;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint
    WHERE conrelid = 'cmap.process_flow'::regclass AND conname = 'process_flow_scope_check'
  ) THEN
    ALTER TABLE cmap.process_flow ADD CONSTRAINT process_flow_scope_check
      CHECK (scope IN ('process', 'case'));
  END IF;
END $$;
