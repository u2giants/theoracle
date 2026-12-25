-- #520 H5: what the AI calls of one New York day cost, by job, model and provider.
-- Estimates for the health panel; nothing is stopped or refused because of them. Idempotent.
CREATE TABLE IF NOT EXISTS cmap.ai_cost_daily (
  day date NOT NULL,                        -- America/New_York
  stage text NOT NULL,                      -- the job the call was for
  model text NOT NULL,
  provider text NOT NULL,
  calls bigint NOT NULL DEFAULT 0,
  input_tokens bigint NOT NULL DEFAULT 0,   -- includes cached_tokens
  cached_tokens bigint NOT NULL DEFAULT 0,
  output_tokens bigint NOT NULL DEFAULT 0,
  usd double precision NOT NULL DEFAULT 0,  -- priced calls only
  unpriced_calls bigint NOT NULL DEFAULT 0, -- no provider figure and no listed price
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (day, stage, model, provider)
);
ALTER TABLE cmap.ai_cost_daily ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON cmap.ai_cost_daily FROM PUBLIC;
