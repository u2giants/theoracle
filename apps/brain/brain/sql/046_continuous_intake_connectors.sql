-- Continuous intake connectors (#768 Step 1.1): per-origin connector health
-- and per-partition watermarks, the monitored staff roster, and authoritative
-- retraction columns on sources and intake items. Idempotent.
-- The roster stays empty here: staff rows are seeded at runtime only
-- (BRAIN_INTAKE_INITIAL_ROSTER or the admin roster endpoint), never in SQL.

CREATE TABLE IF NOT EXISTS cmap.connector_state (
  origin text PRIMARY KEY CHECK (origin IN ('clickup', 'teams_chat', 'email')),
  status text NOT NULL DEFAULT 'healthy'
    CHECK (status IN ('healthy', 'degraded', 'auth_expired', 'rate_limited', 'paused')),
  watermark_at timestamptz,
  -- Per-partition (origin, employee_id) watermarks, so one failing employee
  -- never advances another partition past uncollected items.
  cursor jsonb NOT NULL DEFAULT '{}'::jsonb,
  last_success_at timestamptz,
  last_error_at timestamptz,
  last_error text,
  consecutive_failures int NOT NULL DEFAULT 0,
  backoff_until timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now()
);

INSERT INTO cmap.connector_state (origin)
VALUES ('clickup'), ('teams_chat'), ('email')
ON CONFLICT (origin) DO NOTHING;

CREATE TABLE IF NOT EXISTS cmap.intake_roster (
  employee_id uuid PRIMARY KEY,
  email text,
  display_name text NOT NULL DEFAULT '',
  origins text[] NOT NULL DEFAULT ARRAY['clickup', 'teams_chat', 'email']::text[],
  active boolean NOT NULL DEFAULT true,
  backfill_days int NOT NULL DEFAULT 90 CHECK (backfill_days BETWEEN 1 AND 365),
  backfill_done_at timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS intake_roster_active_idx
  ON cmap.intake_roster (active) WHERE active;

-- Chunk visibility derives from cmap.source.retracted_at IS NULL.
ALTER TABLE cmap.source ADD COLUMN IF NOT EXISTS retracted_at timestamptz;

ALTER TABLE cmap.intake_item
  ADD COLUMN IF NOT EXISTS retracted_at timestamptz,
  ADD COLUMN IF NOT EXISTS suppress_recollect boolean NOT NULL DEFAULT false;
