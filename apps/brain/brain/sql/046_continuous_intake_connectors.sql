-- Continuous intake connectors (#768 Step 1.1): per-origin connector health
-- and per-partition watermarks, the monitored staff roster, and authoritative
-- retraction columns on sources and intake items. Idempotent.
-- The roster stays empty here: staff rows are seeded at runtime only
-- (BRAIN_INTAKE_INITIAL_ROSTER or the admin roster endpoint), never in SQL.

CREATE TABLE IF NOT EXISTS cmap.connector_state (
  origin text PRIMARY KEY CHECK (origin IN ('clickup', 'teams_chat', 'email')),
  status text NOT NULL DEFAULT 'healthy'
    CHECK (status IN ('healthy', 'degraded', 'auth_expired', 'rate_limited', 'paused')),
  -- Latest successful partition watermark, for health reporting only.
  watermark_at timestamptz,
  -- Collection resumes only from cursor[employee_id], or backfills if absent.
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

-- Collectors call this after a successful partition. Updating the stored JSON
-- inside UPDATE serializes concurrent writers without replacing sibling keys.
CREATE OR REPLACE FUNCTION cmap.advance_connector_watermark(
  p_origin text, p_employee_id uuid, p_watermark timestamptz
) RETURNS void LANGUAGE sql STRICT AS $$
  UPDATE cmap.connector_state
  SET cursor = jsonb_set(cursor, ARRAY[p_employee_id::text], to_jsonb(p_watermark)),
      watermark_at = greatest(watermark_at, p_watermark),
      updated_at = now()
  WHERE origin = p_origin
    AND (cursor ->> p_employee_id::text IS NULL
         OR (cursor ->> p_employee_id::text)::timestamptz < p_watermark);
$$;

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

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT FROM pg_constraint
    WHERE conrelid = 'cmap.intake_roster'::regclass AND conname = 'intake_roster_origins_check'
  ) THEN
    ALTER TABLE cmap.intake_roster ADD CONSTRAINT intake_roster_origins_check
      CHECK (origins <@ ARRAY['clickup', 'teams_chat', 'email']::text[]);
  END IF;
END;
$$;

CREATE UNIQUE INDEX IF NOT EXISTS intake_roster_email_idx
  ON cmap.intake_roster (lower(btrim(email))) WHERE email IS NOT NULL;
DROP INDEX IF EXISTS cmap.intake_roster_active_idx;
CREATE INDEX IF NOT EXISTS intake_roster_active_employee_idx
  ON cmap.intake_roster (employee_id) WHERE active;

-- Chunk visibility derives from cmap.source.retracted_at IS NULL.
ALTER TABLE cmap.source ADD COLUMN IF NOT EXISTS retracted_at timestamptz;

ALTER TABLE cmap.intake_item
  ADD COLUMN IF NOT EXISTS retracted_at timestamptz,
  ADD COLUMN IF NOT EXISTS suppress_recollect boolean NOT NULL DEFAULT false;
