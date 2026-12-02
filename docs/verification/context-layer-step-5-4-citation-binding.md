---
summary: "Step 5.4 proof: answers can cite only what the model actually saw, and the company-wide map step runs its batches in parallel safely."
kind: proof
status: done
read-when: continuing plan_context_layer_and_messy_stream_brain.md after Step 5.4, or changing citation checks or the global map step in apps/brain/brain/answer/answer.py
---

# Step 5.4 — citation binding and parallel map step: verification

Issue #768, plan Step 5.4. Synthetic fixtures only.

## Shipped (PR #837)

- `_local_answer` now hands `_finalize_local` only the chunks that fit in the prompt budget (the kept quotes and passages, sections 5 and 6), plus the decision chunks that fit (section 3). Before, it handed over every retrieved chunk, so the model could cite text it never saw.
- `_finalize_citations` takes the final prompt evidence (passages after any compression, kept quotes, kept decisions). A chunk quote must appear word for word both in the stored chunk and in that text. A chunk citation that fails is dropped; it never falls back to a source-level citation. `_compress_passages` is still a word-for-word passthrough, so the compression check guards future compressors.
- `_map_points` runs the 10-report batches four at a time. Each batch counts its own usage, merged afterwards (`_usage_add`). The frontier-call cap is checked before any call, so parallel calls cannot go over it. A point keeps only source ids from reports in its own batch. Order is relevance (high first), then batch, then point. Each worker runs in a copy of the caller's context, so the advisor lens reaches it.

## Tests (gate)

`apps/brain/tests/test_citation_and_parallel_map.py`:
`::test_trimmed_and_compressed_chunks_rejected_from_citations`,
`::test_parallel_map_points_merges_usage_validates_batch_sources_and_preserves_ties`, plus two adversarial cases,
`::test_trimmed_chunk_never_falls_back_to_source_citation` and `::test_parallel_map_respects_frontier_cap_before_calling`.
All four fail on the old code and pass on the new. `tests/test_answer.py`, `tests/test_answer_language.py` and the full brain suite are green locally and in CI.

## Production (2026-12-02 4:03 AM EST)

- Merged as `e296bfe4` (PR #837). Brain CI `46842696962` green; image build `46846582936` green.
- Released with the drain steps in `docs/deployment.md`: drained 4:00 AM EST, waited for 0 running jobs, pinned `BRAIN_IMAGE_TAG=e296bfe4`, Coolify deployment `lle7ouqrtft14srmrioxaqbp` finished, `/health` ok (db and graph true), undrained 4:02 AM EST, jobs running again. The same release carries Step 8.2 (`11ca020f`).
- Pending on #801: a live answer that shows the binding on real data. The provider's account guardrail blocks every model right now, so no live answer can run. The code path is proven by the gate tests above.
