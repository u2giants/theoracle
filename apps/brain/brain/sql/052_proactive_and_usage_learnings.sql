-- Opt-in proactive jobs (#768 Step 8.1). Idempotent. Step 8.2 appends its
-- usage-learning DDL below the Step 8.1 section of this same file.

-- ---------------------------------------------------------------- Step 8.1
-- One row per proactive job. Every job ships disabled and writes only to
-- cmap.proactive_run (the "admin feed"); nothing is sent anywhere.
CREATE TABLE IF NOT EXISTS cmap.proactive_job (
  key text PRIMARY KEY,
  name text NOT NULL,
  schedule_cron text NOT NULL,
  delivery text NOT NULL DEFAULT 'admin_feed' CHECK (delivery IN ('admin_feed','teams_admin')),
  enabled boolean NOT NULL DEFAULT false,
  max_usd_per_run real NOT NULL DEFAULT 0.25 CHECK (max_usd_per_run > 0 AND max_usd_per_run <= 5.0),
  last_run_at timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now()
);

-- One row per run. Latest non-invalidated rows, newest first, ARE the admin feed.
CREATE TABLE IF NOT EXISTS cmap.proactive_run (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  job_key text NOT NULL REFERENCES cmap.proactive_job(key) ON DELETE CASCADE,
  status text NOT NULL CHECK (status IN ('done','skipped','failed')),
  summary_md text NOT NULL DEFAULT '',
  findings jsonb NOT NULL DEFAULT '[]'::jsonb,
  estimated_usd real NOT NULL DEFAULT 0,
  started_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  invalidated_at timestamptz,
  error text
);
CREATE INDEX IF NOT EXISTS proactive_run_feed_idx
  ON cmap.proactive_run (started_at DESC) WHERE invalidated_at IS NULL;

INSERT INTO cmap.proactive_job (key, name, schedule_cron, max_usd_per_run) VALUES
  ('daily_stream_anomalies', 'Daily stream anomalies', '0 7 * * *', 0.25),
  ('role_change_gap_trigger', 'Role change gap trigger', '30 7 * * *', 0.25),
  ('doctor_remediate', 'Doctor: self-healing maintenance', '0 3 * * *', 1.00),
  ('offboarding_handover_check', 'Offboarding handover check', '0 8 * * *', 0.25)
ON CONFLICT (key) DO NOTHING;

-- Sources each run's findings came from, so commit-time forgetting
-- (retract_or_delete_source_data) invalidates only the runs that cite them.
ALTER TABLE cmap.proactive_run
  ADD COLUMN IF NOT EXISTS source_ids uuid[] NOT NULL DEFAULT '{}';

-- "New in the last 24 hours" needs a time on contradictions. Existing rows
-- stay NULL (never reported as new); rows written from now on get now().
ALTER TABLE cmap.contradiction ADD COLUMN IF NOT EXISTS detected_at timestamptz;
ALTER TABLE cmap.contradiction ALTER COLUMN detected_at SET DEFAULT now();
