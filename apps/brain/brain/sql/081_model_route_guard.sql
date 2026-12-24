CREATE TABLE IF NOT EXISTS cmap.model_route_guard (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  stage text NOT NULL,
  provider text NOT NULL,
  primary_model text NOT NULL,
  fallback_model text NOT NULL,
  reason text NOT NULL,
  error_code text,
  http_status int,
  request_id text,
  error_message text NOT NULL,
  active boolean NOT NULL DEFAULT true,
  hit_count int NOT NULL DEFAULT 1,
  notified_at timestamptz,
  notify_error text,
  created_at timestamptz NOT NULL DEFAULT now(),
  cleared_at timestamptz,
  cleared_by uuid
);

CREATE UNIQUE INDEX IF NOT EXISTS model_route_guard_active_uniq
  ON cmap.model_route_guard (stage, provider, primary_model) WHERE active;
