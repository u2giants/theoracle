-- Two kinds of stored disagreement that are none (#520, I1 and F1 live check). Idempotent.
-- Rows are kept and only marked explained, so either change can be taken back.
--
-- 1. The process pass said two documents disagree on a step's order, performer or system
--    although neither cited statement is about that (124 of 127 rows on 2026-12-25).
UPDATE cmap.contradiction k
SET status = 'explained', resolution = 'neither statement says it; found by the #520 live check'
FROM cmap.relation a, cmap.relation b
WHERE a.id = k.relation_a AND b.id = k.relation_b
  AND k.kind = 'true_contradiction' AND k.status = 'open'
  AND ((k.summary LIKE 'Sources disagree on step order: %'
        AND NOT (a.rel_type IN ('PRECEDES', 'HANDS_OFF_TO') AND b.rel_type IN ('PRECEDES', 'HANDS_OFF_TO')))
    OR (k.summary LIKE 'Sources disagree on the performer of step %'
        AND NOT (a.rel_type = 'PERFORMS' AND b.rel_type = 'PERFORMS'))
    OR (k.summary LIKE 'Sources disagree on the system of step %'
        AND NOT (a.rel_type = 'USES' AND b.rel_type = 'USES')));

-- 2. Twelve pairs where the practice follows the rule. The corrected prompt judged every
--    one "same" or "refinement", twice (evals/bakeoffs/2026-12-25-rule-against-practice.md).
WITH wrong AS (
  UPDATE cmap.contradiction
  SET status = 'explained', resolution = 'the practice follows the rule; found by the #520 live check'
  WHERE kind = 'policy_vs_practice' AND status = 'open' AND id IN (
    '287df2a5-96b9-40d7-8902-f5dc1afb8244', '40c091c5-84aa-4393-bd0a-5395df07ce7d',
    '4ecfc40e-57ad-4319-b3b0-7f43fb061003', '54f7f695-880c-4c4a-887e-24fa79d3002f',
    '678daf7c-d807-44de-904a-3b04451d325c', 'a08e1002-9817-4429-b371-a2c254b5b01b',
    'ac54a138-a098-4eaf-86b8-1aaa6c5b6349', 'b523879a-247b-4835-b6b1-8b4507929c8e',
    'bcbb1214-0f8e-487f-acec-2c09a644eac0', 'c1311489-852f-4b2e-b005-25be930dfbab',
    'e239f6ea-e7cd-47de-81af-6f9149a6516b', 'eb04729f-85cc-46ce-8b53-3358acc05d94')
  RETURNING summary
)
UPDATE cmap.open_question q SET state = 'dismissed'
FROM wrong WHERE q.state = 'open' AND q.why = 'Sources disagree: ' || wrong.summary;
