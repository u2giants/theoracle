-- #520 H5: which brain process runs a job, and when it last gave a sign of life
-- (brain/heartbeat.py). A job claimed before this has no process and keeps the old
-- rule: it goes back on the queue when it started before the brain did.
CREATE TABLE IF NOT EXISTS cmap.worker_process (
  id uuid PRIMARY KEY,
  started_at timestamptz NOT NULL DEFAULT now(),
  seen_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE cmap.worker_process ENABLE ROW LEVEL SECURITY;
ALTER TABLE cmap.job ADD COLUMN IF NOT EXISTS worker_id uuid;
-- One row is added at every start; a job whose process is gone from here counts as dead.
DELETE FROM cmap.worker_process WHERE seen_at < now() - interval '7 days';
