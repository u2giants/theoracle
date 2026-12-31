-- #3256: a disagreement whose two sentences were already found elsewhere points to
-- the first one: it is one more place where it is said, not a finding of its own.
-- NULL again when the first one goes; the next scan opens it. Idempotent.
ALTER TABLE cmap.contradiction ADD COLUMN IF NOT EXISTS repeats uuid
  REFERENCES cmap.contradiction(id) ON DELETE SET NULL;
