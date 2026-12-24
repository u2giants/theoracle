-- #520 J2: the stored number a recommendation should move. Idempotent.
ALTER TABLE cmap.recommendation
  ADD COLUMN IF NOT EXISTS metric_id uuid REFERENCES cmap.metric_def(id) ON DELETE SET NULL;
