---
summary: "Company Map model bake-off results: November 2026 stage winners and scores, plus the December document-reader comparison of Muse Ember 1.1 and GPT-6 Luna."
kind: archive
status: done
read-when: a decision or handoff cites a Company Map model stage result, seat winner, or the 2026-12-10 document reader comparison
---

# Company Map model bake-off results

Source: moved from docs/company-map/model-stage-job-brief.md on 2026-12-11

## 2026-12-10 whole-document comparison (#768)

Seven generative candidates each received the same 105 complete Oracle files (251 pages, including 61 multi-page originals). Direct Muse Ember 1.1 and direct GPT-6 Luna both returned all pages for all 105 files and scored 69.8% and 69.9% respectively on embedded-text accuracy. On the one annotated workflow, Luna recovered 58 of 67 directed connections and added four incorrect ones. Ember recovered 53 and added 12. The diagram result covers one workflow, and the sample excluded documents over 16 pages. [Full results and limitations](https://github.com/u2giants/theoracle/issues/768#issuecomment-7598213056).

## 2026-11-03 cycle: results per stage

Detail and per-stage lessons are in the linked files in this folder, under `company-map-2026-11/`.

| Stage | Old seat | Winner (seated) | Runner-up | Key result | Evidence |
|-------|----------|-----------------|-----------|------------|----------|
| 1 Vision | openai/gpt-4.1 | anthropic/claude-sonnet-5.5 (round 2, 2026-11-04; was claude-haiku-5.5) | anthropic/claude-haiku-5.5 (budget; route org charts to openai/gpt-6-luna) | round 2: mean 0.99 over 7 diagrams, 61/67 arrows on the Edge Home flowchart, 30/30 org-chart lines, identical across repeats | [2026-11-04-stage-1-vision-round2.md](company-map-2026-11/2026-11-04-stage-1-vision-round2.md) (round 1: [2026-11-03-stage-1-vision.md](company-map-2026-11/2026-11-03-stage-1-vision.md)) |
| 2 Embeddings | openai/text-embedding-3-large | voyageai/voyage-4-lite | openai/text-embedding-3-large | best alias separation (AUC 0.749); prod re-indexed | [2026-11-03-stage-2-embeddings.md](company-map-2026-11/2026-11-03-stage-2-embeddings.md) |
| 3 Flat fallback | claude-sonnet-4.5 | z-ai/glm-5.3-flash | deepseek/deepseek-v4.1-flash | F1 0.748 vs 0.752 best, ~12× cheaper than the runner-up | [2026-11-03-stage-3-flat-extraction.md](company-map-2026-11/2026-11-03-stage-3-flat-extraction.md) |
| 4 Relations | claude-sonnet-4.5 | meta/muse-spark-1.3-contributor | z-ai/glm-5.3 | F1 0.62, zero failed chunks, ~5.5× cheaper than GLM-5.3 at equal quality | [2026-11-03-stage-4-relations.md](company-map-2026-11/2026-11-03-stage-4-relations.md). Superseded 2026-12-22: [document relations](2026-12-22-document-relations.md) |
| 5 Resolve | claude-sonnet-4.5 | openai/gpt-6-luna | meta/muse-spark-1.3-contributor | tied precision; candidates differ little because fixed rules decide (#353) | [2026-11-03-stage-5-resolve.md](company-map-2026-11/2026-11-03-stage-5-resolve.md) |
| 6 Community reports | claude-sonnet-4.5 | openai/gpt-6-luna | meta/muse-spark-1.3-contributor | quality 0.816, 11/12 valid; one truncation at the output cap (#347) | [2026-11-03-stage-6-community-reports.md](company-map-2026-11/2026-11-03-stage-6-community-reports.md) |
| 7 Answers | claude-haiku-5.5 (assigned) | anthropic/claude-haiku-5.5 | z-ai/glm-5.3-flash | statistical tie on 20 draft questions; GLM first calls came back empty | [2026-11-03-stage-7-answer.md](company-map-2026-11/2026-11-03-stage-7-answer.md) |
| 8 Recommendations | claude-sonnet-4.5 | openai/gpt-6-luna | z-ai/glm-5.3-flash | quality 0.797, grounding 0.84, 20/20 valid | [2026-11-03-stage-8-recommend.md](company-map-2026-11/2026-11-03-stage-8-recommend.md) |
| 9 Grader | claude-sonnet-4.5 (frozen) | openai/gpt-6-luna | anthropic/claude-haiku-5.5 | agreement 0.895, found all 9 planted contradictions | [2026-11-03-stage-9-grader.md](company-map-2026-11/2026-11-03-stage-9-grader.md) |

The 2026-11-01 micro-evals ([2026-11-01-fixture-micro-evals.md](company-map-2026-11/2026-11-01-fixture-micro-evals.md)) were the first pass; the 2026-11-03 per-stage runs supersede their finalists.
