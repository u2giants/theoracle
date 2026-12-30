-- #3071: calls sent to Google's free channel per Pacific day, and when its token
-- limit allows the next one. One row a day, shared by every process. Idempotent.
CREATE TABLE IF NOT EXISTS cmap.google_free_day (
  day date PRIMARY KEY,                 -- America/Los_Angeles, as Google counts
  calls integer NOT NULL DEFAULT 0,     -- sent, refused ones included
  next_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE cmap.google_free_day ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON cmap.google_free_day FROM PUBLIC;
