-- #1920: the waiting questions already written get the short list too (sql/203).
-- Closed ones keep theirs: they are not in the entity index. A disagreement's
-- question lists what it is about already.
-- The old lists are kept. To undo:
--   UPDATE cmap.open_question q SET entity_ids = b.entity_ids
--   FROM cmap.question_list_before_names b WHERE b.question_id = q.id;
CREATE TABLE IF NOT EXISTS cmap.question_list_before_names (
  question_id uuid PRIMARY KEY,
  entity_ids uuid[] NOT NULL
);
ALTER TABLE cmap.question_list_before_names ENABLE ROW LEVEL SECURITY;

INSERT INTO cmap.question_list_before_names (question_id, entity_ids)
SELECT id, entity_ids FROM cmap.open_question
WHERE state IN ('open', 'asked') AND cardinality(entity_ids) > 20
  AND NOT starts_with(COALESCE(why, ''), 'Sources disagree: ')
ON CONFLICT (question_id) DO NOTHING;

-- Each must have its report's fingerprint before its list goes.
INSERT INTO cmap.question_list_key (question_id, list_key)
SELECT question_id, md5(entity_ids::text)::uuid FROM cmap.question_list_before_names
ON CONFLICT (question_id) DO NOTHING;

UPDATE cmap.open_question q SET entity_ids = cmap.named_in(q.question, b.entity_ids)
FROM cmap.question_list_before_names b
WHERE b.question_id = q.id AND q.entity_ids = b.entity_ids;
