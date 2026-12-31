-- #1920: a report's question listed every member of its report, up to 445,000
-- ids, so a withdrawal that rewrote 33 questions put 3.9 million ids into the
-- entity index again. It now lists only the members its own words name, at most
-- 20. Which report it belongs to is its fingerprint (sql/197), written by the
-- build from all the members, so the trigger that made it from the list goes.
DROP TRIGGER IF EXISTS question_list_key ON cmap.open_question;
DROP FUNCTION IF EXISTS cmap.keep_question_list_key();

CREATE INDEX IF NOT EXISTS entity_alias_entity_idx ON cmap.entity_alias (entity_id);

-- The entries of ``ids`` that ``question`` names, by any of their names, as
-- whole words; a trailing "s" is allowed. The longest names win.
CREATE OR REPLACE FUNCTION cmap.named_in(question text, ids uuid[]) RETURNS uuid[]
LANGUAGE sql STABLE AS $$
  WITH said AS (
    SELECT ' ' || regexp_replace(lower(question), '[^[:alnum:]]+', ' ', 'g') || ' ' AS words
  ),
  names AS (
    SELECT e.id, e.canonical_name AS name
    FROM unnest(ids) AS m(id) JOIN cmap.entity e ON e.id = m.id
    UNION ALL
    SELECT a.entity_id, a.normalized_name
    FROM unnest(ids) AS m(id) JOIN cmap.entity_alias a ON a.entity_id = m.id
  ),
  found AS (
    SELECT n.id, max(length(k.name)) AS length
    FROM names n
    CROSS JOIN LATERAL (
      SELECT btrim(regexp_replace(lower(n.name), '[^[:alnum:]]+', ' ', 'g')) AS name
    ) k
    CROSS JOIN said
    WHERE length(k.name) >= 3
      AND (strpos(said.words, ' ' || k.name || ' ') > 0
        OR strpos(said.words, ' ' || k.name || 's ') > 0)
    GROUP BY n.id
  )
  SELECT COALESCE(array_agg(top.id ORDER BY top.id), '{}')
  FROM (SELECT id FROM found ORDER BY length DESC, id LIMIT 20) top
$$;
