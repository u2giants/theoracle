-- popcre/shared-db#8064: terms read from POP's glossary page (standard-terms.md).
-- ``avoid`` is the page's "Do not use" cell. ``from_page`` marks the rows the
-- business rules sync owns: it rewrites them from the page on every run.
ALTER TABLE cmap.business_term ADD COLUMN IF NOT EXISTS avoid text NOT NULL DEFAULT '';
ALTER TABLE cmap.business_term ADD COLUMN IF NOT EXISTS from_page boolean NOT NULL DEFAULT false;

-- The department descriptions (022) go into prompts: say "approval" there too.
UPDATE cmap.function SET description = replace(description,
  'Licensor submissions, approvals and sign-off:', 'Licensor submissions and approvals:')
  WHERE key = 'licensing';
UPDATE cmap.function SET description = replace(description,
  'sample reviews and sample sign-off before', 'sample reviews and sample approval before')
  WHERE key = 'sampling';
