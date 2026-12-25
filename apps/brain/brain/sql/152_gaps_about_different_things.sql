-- Seven stored disagreements that are none (#520, live check of 2026-12-25). Idempotent.
-- Rows are kept and only marked explained, so the change can be taken back.
-- Four "rule against practice" pairs are about different acts, or say only that people do
-- not know a rule; the corrected prompt judged each "refinement", twice
-- (evals/bakeoffs/2026-12-25-rule-against-practice.md). Three "step order" rows cite
-- statements that agree or are about different submissions.
WITH wrong AS (
  UPDATE cmap.contradiction
  SET status = 'explained', resolution = 'the statements do not oppose each other; found by the #520 live check'
  WHERE status = 'open' AND id IN (
    'aed74598-10d9-4f75-b12b-f6356f90dbe6', '8e337e01-c822-4fe2-aa01-a8e3d7989b65',
    'f38e0571-c5c3-4f27-9738-d754b6a3e6f6', '18da244f-25a7-4ec8-bc34-3be968554fa0',
    '7379299b-ec56-410d-a1fd-15325fedbb20', 'c0a8e5e7-fa00-4bfb-918d-84aad3b967e1',
    '3948f64c-2f03-4471-ba66-2a437cd71fb4')
  RETURNING summary
)
UPDATE cmap.open_question q SET state = 'dismissed'
FROM wrong WHERE q.state = 'open' AND q.why = 'Sources disagree: ' || wrong.summary;
