-- #1920: fingerprints for the questions written before 197. A file of its own,
-- so that this long read holds no lock that keeps questions from being written.
-- A row the trigger writes meanwhile wins.
INSERT INTO cmap.question_list_key (question_id, list_key)
SELECT id, md5(entity_ids::text)::uuid FROM cmap.open_question
ON CONFLICT (question_id) DO NOTHING;
