-- Stage 8.3 only. Apply manually after live acceptance and a verified Backrest
-- backup and WAL recovery point. This directory is outside ops.migrate's inputs.
BEGIN;
SET LOCAL lock_timeout = '15s';

-- These trigger functions also belong to retained source and chunk tables.
-- CASCADE removes their dependent rollup triggers from those tables.
DROP FUNCTION IF EXISTS
    cmap.rollup_mark_mention(), cmap.rollup_mark_mention_removed(),
    cmap.rollup_mark_chunk_function(), cmap.rollup_mark_chunk_function_removed(),
    cmap.rollup_mark_chunk(), cmap.rollup_mark_source(),
    cmap.rollup_mark_source_function(), cmap.rollup_mark_entity_function()
    CASCADE;

DROP TABLE IF EXISTS
    cmap.mention, cmap.entity, cmap.entity_alias, cmap.entity_vector, cmap.relation,
    cmap.relation_fact, cmap.community, cmap.held_report, cmap.contradiction,
    cmap.process_flow, cmap.flow_step, cmap.rollup_change, cmap.entity_function,
    cmap.relation_fact_dirty, cmap.entity_recount, cmap.entity_vector_backfill,
    cmap.community_clustering, cmap.entity_signature, cmap.entity_signature_backfill
    CASCADE;

COMMIT;
