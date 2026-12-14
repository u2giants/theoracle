-- #768: a finished OpenAI flex answer, keyed by the exact request line, so a
-- brain restart mid-bundle replays finished rounds instead of paying for and
-- waiting on them again. No relations bundle finished between 12:29 and 4:38
-- AM EST on 2026-12-14 because six releases restarted every bundle mid-round.
-- Relations only; rows are replayed for at most 6 hours (FLEX_CACHE_HOURS).
CREATE TABLE IF NOT EXISTS cmap.flex_result_cache (
  request_hash text PRIMARY KEY,
  payload jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS flex_result_cache_created_idx
  ON cmap.flex_result_cache (created_at);
