-- #768: the path each ClickUp task takes, not just where it is now.
-- One row per step. kind: 'webhook' (ClickUp told us live), 'history'
-- (ClickUp's own status history), 'inferred' (rebuilt from stored dates).
CREATE TABLE IF NOT EXISTS cmap.clickup_task_event (
  id          bigserial PRIMARY KEY,
  event_key   text NOT NULL UNIQUE,
  task_id     text NOT NULL,
  kind        text NOT NULL CHECK (kind IN ('webhook','history','inferred')),
  field       text NOT NULL,
  before      jsonb,
  after       jsonb,
  actor_ref   text,
  at          timestamptz NOT NULL,
  raw         jsonb,
  recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS clickup_task_event_task_at ON cmap.clickup_task_event (task_id, at);

-- Webhooks ClickUp sends to us; the secret signs each delivery.
CREATE TABLE IF NOT EXISTS cmap.clickup_webhook (
  webhook_id text PRIMARY KEY,
  team_id    text NOT NULL,
  secret     text NOT NULL,
  endpoint   text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON cmap.clickup_webhook FROM PUBLIC;
