-- #2392: a decision outlives its source list. Older cards have only the
-- problem, never a trustworthy list to restore. Keep exact match keys private.
ALTER TABLE cmap.recommendation
  ADD COLUMN IF NOT EXISTS problem_key uuid GENERATED ALWAYS AS
    (cmap.passage_key(lower(btrim(problem)))) STORED,
  ADD COLUMN IF NOT EXISTS finding_keys uuid[] NOT NULL DEFAULT '{}';
