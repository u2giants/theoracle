---
summary: "Index of every bake-off record in this repo."
kind: living
status: current
read-when: looking for any model or tool comparison result
---

# Bake-off register

All model and tool bake-off results live here. Other docs link here instead of holding results.

| Date (EST) | Task | Compared | Winner / decision | Record |
| --- | --- | --- | --- | --- |
| 2026-12-25 | Finding private talk in email and chats | Muse Ember 1.1, GLM-5.3 Flash | Ship the rule on both: all 18 private conversations caught in every run, none of 4 business ones marked. | [Results and archive](2026-12-25-private-messages.md) |
| 2026-12-25 | Reading wide, almost blank table rows | Muse Ember 1.1 at low and minimal effort, with and without blank columns; GLM-5.3 Flash | Leave out the blank columns: 25 of 27 rows answered, against none. Minimal effort only for the second try. | [Results and archive](2026-12-25-blank-table-rows.md) |
| 2026-12-25 | Deciding whether practice differs from a written rule | Old and new prompt wording on GPT-6 Luna | Ship the new wording: 0 of 31 false gaps against 12, and all 8 real gaps found. | [Results and archive](2026-12-25-rule-against-practice.md) |
| 2026-12-24 | Finding private talk in Teams calls | Muse Ember 1.1, GLM-5.3 Flash, DeepSeek V4.1 Flash 1214, Mistral 5 Flash, Liquid D1.3 Ultra | Ship Muse Ember with no backup model: 0 of 106 clearly private lines missed. A call with 11% or more private words is left out, which catches the three known private calls in every run. | [Results and archive](2026-12-24-meeting-private-talk.md) |
| 2026-12-24 | Removing the fluff from meeting transcripts | Liquid D1.3 Ultra, DeepSeek V4.1 Flash 1214, Mistral 5 Flash, GLM-5.3 Flash, Hy4 Flash | Ship Liquid at a 0.9 cutoff with fixed keep-rules: 65% to 70% of fluff removed, 1 of 124 work lines lost, no number lost in 21 transcripts. DeepSeek scored higher and is the replacement. | [Results and archive](2026-12-24-meeting-fluff.md) |
| 2026-12-23 | Document connections as built into Oracle | The shipped two-model code against the trial harness and one prompt | Ship it: 78% precision and 69% recall, against 76% and 23% for one prompt. | [Results and archive](2026-12-23-document-relations-production.md) |
| 2026-12-22 | Raising the document connection scores | Single prompts against a find-then-label pipeline of cheap models | The pipeline wins: 82% precision and 81% recall, against 77% and 27% for the best single prompt. | [Results and archive](2026-12-22-document-relations-pipeline.md) |
| 2026-12-22 | Finding connections in uploaded documents (`relations` stage) | Gemini Decision 2, Mistral 5 Flash, DeepSeek V4.1 Flash 1214, Muse Ember 1.1, Savant 1.5, GLM-5.3 Flash, Haiku 5.5, Hy4 Flash, GPT-6 Luna, ScaleDown Extract | Gemini Decision 2 wins (F1 0.65) but needs an adapter. Mistral 5 Flash (0.47) is the best drop-in and backup. | [Results and archive](2026-12-22-document-relations.md) |
| 2026-12-22 | Linked sales-order evidence | Eight models plus Savant expanded | Keep Haiku 5.5. Added evidence resolved 12 unknowns twice. | [Results and archive](2026-12-22-linked-orders.md) |
| 2026-12-22 | Muse Ember 1.1 on the frozen Oracle sales-order benchmark | Muse Ember 1.1 against the original common-evidence results | Ember tied first at 120/120 grounded answers. Keep Haiku 5.5. | [Results and evidence archive](2026-12-22-oracle-order-ember.md) |
| 2026-12-21 | Oracle order investigations on 12 real sales orders | Savant 1.5 with common and expanded evidence, Claude Haiku 5.5, GLM 5.3 Flash, GPT-6 Luna, Mistral 5 Flash, Hy4 Flash, and DeepSeek V4.1 Flash 1214 | Keep Haiku 5.5. Luna, DeepSeek, and Savant tied Haiku. Expanded structured history added no correct answers. | [Results and evidence archive](2026-12-21-oracle-order-context.md) |

- 2026-12-17 Engineering evidence limits blind baseline. Codex Sol medium and Antigravity Gemini 3.1 Pro on Linux. Correct outputs 2/3 and 0/3. Primary section reads 1/3 and 2/3. Retain existing checks. [Independent pilot evidence and repeat trials](https://github.com/popcre/ai-devops/blob/main/evals/bakeoffs/repo-knowledge/README.md).

- [MODEL_BAKEOFF_SPEC.md](MODEL_BAKEOFF_SPEC.md) — July 2026 protocol for empirically choosing a model for each pass of the retired macro-first pipeline; superseded by the Company Map job brief.
- [company-map-2026-11/2026-11-01-fixture-micro-evals.md](company-map-2026-11/2026-11-01-fixture-micro-evals.md) — Fixture micro-evaluation outputs of 2026-11-01 that feed the model bake-off results table.
- [company-map-2026-11/2026-11-03-stage-1-vision-lessons.md](company-map-2026-11/2026-11-03-stage-1-vision-lessons.md) — Lessons from the stage 1 vision bake-off of 2026-11-03: method, traps and what to change on a re-run.
- [company-map-2026-11/2026-11-03-stage-1-vision.md](company-map-2026-11/2026-11-03-stage-1-vision.md) — Results of the stage 1 vision transcription bake-off of 2026-11-03: candidates, scores and winner for BRAIN_VISION_MODEL.
- [company-map-2026-11/2026-11-03-stage-2-embeddings-learnings.md](company-map-2026-11/2026-11-03-stage-2-embeddings-learnings.md) — Learnings and reproduction notes from the stage 2 embeddings bake-off of 2026-11-03.
- [company-map-2026-11/2026-11-03-stage-2-embeddings.md](company-map-2026-11/2026-11-03-stage-2-embeddings.md) — Results of the stage 2 embeddings bake-off of 2026-11-03: candidates, availability, price and scores.
- [company-map-2026-11/2026-11-03-stage-3-flat-extraction.md](company-map-2026-11/2026-11-03-stage-3-flat-extraction.md) — Results of the stage 3 flat-extraction fallback bake-off of 2026-11-03: candidates, pricing and scores.
- [company-map-2026-11/2026-11-03-stage-3-learnings.md](company-map-2026-11/2026-11-03-stage-3-learnings.md) — What the stage 3 flat-extraction bake-off session of 2026-11-03 learned about method and pitfalls.
- [company-map-2026-11/2026-11-03-stage-4-relations-lessons.md](company-map-2026-11/2026-11-03-stage-4-relations-lessons.md) — Lessons from the stage 4 relationship-extraction bake-off of 2026-11-03.
- [company-map-2026-11/2026-11-03-stage-4-relations.md](company-map-2026-11/2026-11-03-stage-4-relations.md) — Results of the stage 4 relationship-extraction bake-off of 2026-11-03: winner Muse Spark, runner-up GLM, with recall and precision.
- [company-map-2026-11/2026-11-03-stage-5-resolve-lessons.md](company-map-2026-11/2026-11-03-stage-5-resolve-lessons.md) — Lessons from the stage 5 entity-resolution bake-off of 2026-11-03, including how resolve works for future evaluations.
- [company-map-2026-11/2026-11-03-stage-5-resolve.md](company-map-2026-11/2026-11-03-stage-5-resolve.md) — Results of the stage 5 entity-resolution bake-off of 2026-11-03: four candidates, winner GPT-6 Luna.
- [company-map-2026-11/2026-11-03-stage-6-community-reports.md](company-map-2026-11/2026-11-03-stage-6-community-reports.md) — Results of the stage 6 community-reports bake-off of 2026-11-03: six candidates graded on twelve reports.
- [company-map-2026-11/2026-11-03-stage-6-learnings.md](company-map-2026-11/2026-11-03-stage-6-learnings.md) — Learnings from the stage 6 community-reports bake-off, chiefly the 4,000-token output cap finding.
- [company-map-2026-11/2026-11-03-stage-7-answer-lessons.md](company-map-2026-11/2026-11-03-stage-7-answer-lessons.md) — Lessons from the stage 7 question-answering bake-off of 2026-11-03 and what a re-run should do differently.
- [company-map-2026-11/2026-11-03-stage-7-answer.md](company-map-2026-11/2026-11-03-stage-7-answer.md) — Results of the stage 7 question-answering bake-off of 2026-11-03 for BRAIN_CHAT_MODEL on twenty draft questions.
- [company-map-2026-11/2026-11-03-stage-8-recommend-learnings.md](company-map-2026-11/2026-11-03-stage-8-recommend-learnings.md) — Method lessons, traps and costs from the stage 8 recommendations bake-off of 2026-11-03.
- [company-map-2026-11/2026-11-03-stage-8-recommend.md](company-map-2026-11/2026-11-03-stage-8-recommend.md) — Results of the stage 8 recommendations bake-off of 2026-11-03: winner GPT-6 Luna, runner-up GLM 5.3 Flash.
- [company-map-2026-11/2026-11-03-stage-9-grader-lessons.md](company-map-2026-11/2026-11-03-stage-9-grader-lessons.md) — Reasoning and method details from the stage 9 evaluation-grader bake-off of 2026-11-03.
- [company-map-2026-11/2026-11-03-stage-9-grader.md](company-map-2026-11/2026-11-03-stage-9-grader.md) — Results of the stage 9 evaluation-grader bake-off of 2026-11-03 for BRAIN_EVAL_MODEL.
- [company-map-2026-11/2026-11-04-bake-off-followups.md](company-map-2026-11/2026-11-04-bake-off-followups.md) — Follow-up measurements of 2026-11-04 for the nine-stage bake-off: larger samples and repeat runs on cloned databases.
- [company-map-2026-11/2026-11-04-stage-1-second-diagram.md](company-map-2026-11/2026-11-04-stage-1-second-diagram.md) — Stage 1 vision check on a second dense real diagram (2026-11-04) to test whether the ranking held.
- [company-map-2026-11/2026-11-04-stage-1-vision-round2.md](company-map-2026-11/2026-11-04-stage-1-vision-round2.md) — Round 2 of the stage 1 vision bake-off (2026-11-04): seven diagrams, ten candidate models, production prompt.
- [company-map-model-stage-results.md](company-map-model-stage-results.md) — Company Map model bake-off results: the 2026-11-03 per-stage winners, runners-up and scores, and the 2026-12-10 document-reader comparison (Muse Ember 1.1 vs GPT-6 Luna).
- [decision-model-consolidation-2026-12.md](decision-model-consolidation-2026-12.md) — Live 2026-12-01 benchmark results behind consolidating Decisions on OpenRouter liquid/d1.3-ultra and retiring scaledown.ai: accuracy, latency, reliability, price per candidate function.
- [image-reading-2026-12-10/results.md](image-reading-2026-12-10/results.md) — General image-reading bake-off results, metrics, generated fixtures, and answer keys.
- [muse-ember-1.1-2026-12.md](muse-ember-1.1-2026-12.md) — 38-function, 1,140-pair blind bake-off of Meta Muse Ember 1.1 vs Oracle incumbents (GPT-6 Luna, Haiku 5.5, GLM-5.3-Flash), judged by Opus 5.5 and Gemini 4. Corrected 2026-12-24: several tasks did not test production inputs.
- [pm-intake-2026-11/2026-11-19-pm-intake-flat-extraction.md](pm-intake-2026-11/2026-11-19-pm-intake-flat-extraction.md) — Step 2.2 results for GLM-5.3 Flash and two ScaleDown Extract configurations on the private intake reference.
- [pm-intake-2026-11/2026-11-20-pm-intake-relations.md](pm-intake-2026-11/2026-11-20-pm-intake-relations.md) — Step 2.3 archive replay results for four relations candidates and the GLM-to-Luna fallback in the private intake sandbox.
- [pm-intake-2026-11/2026-11-21-pm-intake-step-2-3-qualification.md](pm-intake-2026-11/2026-11-21-pm-intake-step-2-3-qualification.md) — Step 2.3 protected blind-review calibration, live call-shape variant and fallback results, and 350-thread forecast for issue 607.
- [pm-intake-2026-11/2026-11-21-pm-intake-tuning-and-frontier-check.md](pm-intake-2026-11/2026-11-21-pm-intake-tuning-and-frontier-check.md) — Step 2.3 addendum (#607): blind scores across 11 routes (incl. frontier diagnostics), message-prompt tuning, and flat-mention bottleneck.
- [pm-intake-2026-11/2026-11-22-pm-intake-luna-v7-qualification.md](pm-intake-2026-11/2026-11-22-pm-intake-luna-v7-qualification.md) — Step 2.3 qualification proof (#607): three-pass GPT-6 Luna clears correctness, recall, quote, truncation, and 15-question brain/eval gates.
- [pm-intake-2026-11/2026-11-22-pm-intake-step-2-4-and-2-5-proof.md](pm-intake-2026-11/2026-11-22-pm-intake-step-2-4-and-2-5-proof.md) — Steps 2.4 & 2.5 proof (#607): OpenAI native /v1/batches + prefix-cache measurement on 100 passages, and ScaleDown vs GPT-6 Luna function sorting.
- [pm-intake-2026-11/2026-11-colab-openweight-tuning.md](pm-intake-2026-11/2026-11-colab-openweight-tuning.md) — Step 1.3 sandbox proof: zero-shot open-weight vLLM guided-JSON bake-off on 50 tuning threads across Qwen2.5-32B, Qwen3-32B, and Qwen2.5-14B (#664).
- [pm-intake-2026-11/2026-11-colab-relations-qualification.md](pm-intake-2026-11/2026-11-colab-relations-qualification.md) — Phase 2 proof: holdout-isolated QLoRA adapter training on tuning_50 and blind held-out evaluation on 30 frozen Step 2.1 gold threads across A100 and L4 (#664).
- [pm-intake-cloud-candidate-results-2026-11.md](pm-intake-cloud-candidate-results-2026-11.md) — November 2026 cloud-candidate results for message intake relations and function assignment: zero-shot L8 candidates vs the correctness gate, and ScaleDown classify vs gpt-6-luna cost and accuracy.
- [subq-2026-12.md](subq-2026-12.md) — December 2026 bake-off of SubQ Savant 1.4 / Snap 1.2 against Oracle's current batch-stage models on real production inputs; verdict and rerun recipe.
- [subq-feedback-for-subq.md](subq-feedback-for-subq.md) — Feedback written for SubQ (the vendor) on Savant 1.4 and Snap 1.2: how Oracle uses Savant, the concurrency we need, strengths, weaknesses, comparison with GPT-6 Luna and Claude Haiku, and what we want from their models.
- [subq-free-week.md](subq-free-week.md) — Archived SubQ Savant free-week guide and feedback log. The owner rule expired on 2026-12-13.
- [test-code-extraction-model-comparison-2026-06.md](test-code-extraction-model-comparison-2026-06.md) — June 2026 extraction model bake-off on the diagram test document (gpt-4o-mini, gpt-4.1-mini, Gemini 2.5 Flash variants, Gemini 3.1 Flash Lite) and the vision side-finding.
- [workflow-diagrams-2026-12-10/results.md](workflow-diagrams-2026-12-10/results.md) — Workflow diagram model comparison, selected model, and reproducible synthetic evidence.
- [workflow-read.md](workflow-read.md) — Record of the August 2026 workflow-read model bake-off for the responsibility reader of the retired pipeline: candidates, scores, decision.
