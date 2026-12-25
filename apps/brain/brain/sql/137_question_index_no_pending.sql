-- #1920: a question's list can hold 280,000 names. By default new ones wait in an
-- unsorted part of this index (up to 4 MB) that every lookup reads from start to end:
-- about 9 ms each, and the questions page makes 5,000 of them. File them at once.
ALTER INDEX cmap.open_question_entity_ids_gin_idx SET (fastupdate = off);
SELECT gin_clean_pending_list('cmap.open_question_entity_ids_gin_idx'::regclass);
