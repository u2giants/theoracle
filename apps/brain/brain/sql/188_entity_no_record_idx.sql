-- #2263: names whose description has no record of the documents it was written
-- from. Job finish_closing counts them and picks from them; without this it reads
-- all of cmap.entity. New descriptions have a record, so it only shrinks.
-- Never add mention_count: no index holds it, so a recount writes the row in place.
CREATE INDEX CONCURRENTLY IF NOT EXISTS entity_no_record_idx
  ON cmap.entity (id)
  WHERE description_sources IS NULL AND description <> '';
