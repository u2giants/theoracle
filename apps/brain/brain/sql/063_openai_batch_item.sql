-- #993: remember which OpenAI batch each request went into, so a brain
-- restart waits on the batch already sent instead of sending (and paying
-- for) it again. One row per request, keyed by a hash of the exact request.
-- Rows are removed when the batch is collected and expire after 24 hours,
-- OpenAI's completion window.
CREATE TABLE IF NOT EXISTS cmap.openai_batch_item (
  request_hash text PRIMARY KEY,
  batch_id text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS openai_batch_item_batch_idx
  ON cmap.openai_batch_item (batch_id);
