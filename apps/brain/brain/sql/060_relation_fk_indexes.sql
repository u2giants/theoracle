-- #768: re-reading a source deletes its passages, which cascades into
-- cmap.relation through chunk_id, from_mention_id and to_mention_id, and
-- clears superseded_by_relation_id on the survivors. None of those columns had
-- a full index (057 adds only a partial chunk_id one), so every deleted
-- passage, mention and relation scanned the whole table and long email
-- re-reads died on "canceling statement due to statement timeout".
-- Plain (non-concurrent) builds: the table is ~200 MB, a few seconds each.
CREATE INDEX IF NOT EXISTS relation_chunk_idx ON cmap.relation (chunk_id);
CREATE INDEX IF NOT EXISTS relation_from_mention_idx ON cmap.relation (from_mention_id);
CREATE INDEX IF NOT EXISTS relation_to_mention_idx ON cmap.relation (to_mention_id);
CREATE INDEX IF NOT EXISTS relation_superseded_by_idx ON cmap.relation (superseded_by_relation_id)
  WHERE superseded_by_relation_id IS NOT NULL;
