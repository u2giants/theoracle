-- #1920: the closest POP business rules get a seat in every answer. Comparing
-- each live rule passage with the question read thousands of pages, and from a
-- busy disk the search was cancelled. This small vector index holds only rule
-- passages, at half precision (two to four fit a page), so the search reads the
-- index and the few passages it takes; their exact distance orders them. A
-- withdrawn rule's passages lose their vector and so leave it at once.
CREATE INDEX CONCURRENTLY IF NOT EXISTS chunk_rule_embedding_idx
  ON cmap.chunk USING hnsw ((embedding::halfvec(1024)) halfvec_cosine_ops)
  WHERE (locator->>'origin') = 'business_rules';
