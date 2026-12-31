-- #1920: the word search over names also takes the names that carry a renamed
-- spelling. Finding those few read all 716,000 spellings (70 MB) per question.
CREATE INDEX CONCURRENTLY IF NOT EXISTS entity_alias_correction_idx
  ON cmap.entity_alias (entity_id)
  WHERE source = 'correction';
