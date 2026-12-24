-- #768 Step 4.2: keep the subject and decider as the source wrote them, and
-- whether the extractor called the item a routine step. An entity link alone
-- lost every name the map has no entity for. NULL subject_text marks a record
-- saved before these columns; extract/decisions.py fills those in small
-- batches from cmap.extraction, with no model call.
ALTER TABLE cmap.decision_record ADD COLUMN IF NOT EXISTS subject_text text;
ALTER TABLE cmap.decision_record ADD COLUMN IF NOT EXISTS decider_text text;
ALTER TABLE cmap.decision_record ADD COLUMN IF NOT EXISTS routine boolean NOT NULL DEFAULT false;
