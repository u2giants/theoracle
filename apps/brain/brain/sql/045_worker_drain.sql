-- Durable worker drain switch (#734): pauses scheduling and claiming across
-- every lane without interrupting jobs already running; survives restarts.
CREATE TABLE IF NOT EXISTS cmap.worker_setting (
  id boolean PRIMARY KEY DEFAULT true CHECK (id),
  draining boolean NOT NULL DEFAULT false,
  reason text,
  updated_by text,
  updated_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO cmap.worker_setting (id, draining)
VALUES (true, false)
ON CONFLICT (id) DO NOTHING;
