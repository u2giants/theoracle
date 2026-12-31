-- #1920: give back the room the long lists took in the entity index (501 MB).
-- After sql/204 the waiting questions hold few ids, so this takes moments.
REINDEX INDEX cmap.open_question_entity_ids_gin_idx;
