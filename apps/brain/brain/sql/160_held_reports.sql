-- #1921: a report that used a conversation now stored with private lines cut
-- waits here, blank on the map, until it is asked about those lines (job
-- check_held_reports). The text is what the report had; the removed lines are
-- never stored.
CREATE TABLE IF NOT EXISTS cmap.held_report (
  community_id uuid PRIMARY KEY REFERENCES cmap.community(id) ON DELETE CASCADE,
  title text,
  report_md text NOT NULL,
  findings jsonb,
  content_hash text,
  incomplete boolean NOT NULL,
  rewrite_sources uuid[],
  entity_ids uuid[],
  source_ids uuid[] NOT NULL,     -- what the report rested on
  closed uuid[] NOT NULL,         -- of those, already not open to all when it was held
  replaced jsonb NOT NULL,        -- {old source id: cut version's source id}
  stored boolean NOT NULL DEFAULT false,  -- cut by the job for stored conversations
  held_at timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE cmap.held_report ENABLE ROW LEVEL SECURITY;

-- Sources closed to the company that this text was asked about and does not
-- carry. They stay in source_ids, so it is still known what the text rests on.
ALTER TABLE cmap.community ADD COLUMN IF NOT EXISTS cleared_ids uuid[];
