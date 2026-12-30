-- #520, Q202: what Oracle spent when a day reached the daily limit for all AI, once per
-- New York day, and an administrator's permission to go on that day. Idempotent.
CREATE TABLE IF NOT EXISTS cmap.spending_report (
  day date PRIMARY KEY,                     -- America/New_York
  reached_at timestamptz NOT NULL DEFAULT now(),
  limit_usd double precision NOT NULL,
  body text,                                -- empty until it has been written
  sent_at timestamptz,
  send_tries integer NOT NULL DEFAULT 0,
  send_error text,
  allowed_at timestamptz,
  allowed_by uuid,                          -- public.employees.id
  allowed_usd double precision              -- the day's new limit; empty: no limit that day
);
ALTER TABLE cmap.spending_report ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON cmap.spending_report FROM PUBLIC;
