-- #2030: a general intake run resumes where the last one stopped.
-- The default stamps existing rows without rewriting the table.
ALTER TABLE cmap.intake_thread
  ADD COLUMN IF NOT EXISTS ingested_at timestamptz NOT NULL DEFAULT now();
