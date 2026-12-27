-- #1920: the short numbers that wait, checked by every resolve run. By name alone
-- the check read all waiting names (594,000 for 9,600 numbers) and ran out of time.
-- The WHERE is word for word the one of release_told_numbers.
CREATE INDEX CONCURRENTLY IF NOT EXISTS mention_waiting_short_number_idx
  ON cmap.mention (entity_type)
  WHERE entity_id IS NULL AND waits_since IS NOT NULL
    AND normalized_name ~ '^[0-9]{1,4}$';
