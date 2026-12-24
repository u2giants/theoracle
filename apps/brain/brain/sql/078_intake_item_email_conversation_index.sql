-- #768 B1/C3: the A1 Graph source check looks up Oracle's email by stored
-- conversationId (a1_graph_capture ORACLE_SQL). With no index it scanned every
-- email row's raw JSON: up to 597 s, so the check hit the statement timeout and,
-- while running, held the intake lane and blocked the email delta (2026-12-14).
-- CONCURRENTLY: no write lock while workers run (run_sql uses autocommit).
-- An INVALID index from an interrupted build is dropped and rebuilt by run_sql.
CREATE INDEX CONCURRENTLY IF NOT EXISTS intake_item_email_conversation_idx
  ON cmap.intake_item ((raw->>'conversationId'))
  WHERE origin = 'email';
