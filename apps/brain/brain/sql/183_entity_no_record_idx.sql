-- #2263: names whose description has no record of the documents it was written
-- from, most mentioned first. Job finish_closing counts them and picks from them;
-- without this it reads all of cmap.entity. No new row is added to it, so it shrinks.
CREATE INDEX CONCURRENTLY IF NOT EXISTS entity_no_record_idx
  ON cmap.entity (mention_count DESC)
  WHERE description_sources IS NULL AND description <> '';
