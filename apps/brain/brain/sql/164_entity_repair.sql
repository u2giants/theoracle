-- #520 G3: what a name repair changed, so it can be put back (brain/resolve/repair_write.py).
-- One row per changed row: the column it moved, or the row as it was. Names and
-- ids only; an entity's description is never kept here.
CREATE TABLE IF NOT EXISTS cmap.entity_repair (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  job_id uuid NOT NULL,
  table_name text NOT NULL,
  column_name text NOT NULL DEFAULT '',
  row_key jsonb,
  from_id uuid NOT NULL,
  to_id uuid NOT NULL,
  old_row jsonb,
  at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS entity_repair_job_idx ON cmap.entity_repair (job_id, id);
ALTER TABLE cmap.entity_repair ENABLE ROW LEVEL SECURITY;
