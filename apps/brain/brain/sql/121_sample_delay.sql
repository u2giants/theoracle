-- #2197 (Q79): which step used up the time on each licensed sample.
-- Derived rows, written again by the daily pass. Idempotent.
CREATE TABLE IF NOT EXISTS cmap.sample_delay (
  item_id integer PRIMARY KEY,              -- DesignFlow item
  sku text NOT NULL,
  licensor text NOT NULL,
  product_type text,                        -- name on DesignFlow's own stage list
  factory text,
  approved_on date NOT NULL,
  photos_on date NOT NULL,
  step text NOT NULL CHECK (step IN ('on_time', 'waiting_for_order', 'licensor_approval',
    'our_revision', 'files_sent', 'factory', 'cause_not_known', 'not_judged')),
  late_days integer,
  reason text NOT NULL DEFAULT 'not_stated',
  -- {step: {"actual": days, "allowed": days}}
  spans jsonb NOT NULL DEFAULT '{}'::jsonb,
  -- What was read in the mail, each date with the words that show it. Never shown to users.
  reading jsonb NOT NULL DEFAULT '{}'::jsonb,
  read_hash text NOT NULL,
  source_ids uuid[] NOT NULL DEFAULT '{}',
  judged_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS sample_delay_photos_idx ON cmap.sample_delay (photos_on DESC);
