---
summary: "Step 5.3 proof: eval retrieval_recall, budget_survival_recall, six multi-hop fixtures, /map/eval columns, tests, and production state."
kind: proof
status: done
read-when: continuing plan_context_layer_and_messy_stream_brain.md Step 5.5, or reading recall numbers on /map/eval
---

# Step 5.3 — eval recall metrics and multi-hop fixtures: verification

Issue #768, plan `plan_context_layer_and_messy_stream_brain.md` Step 5.3. Counts only; no names or source text.

## Shipped

- `apps/brain/brain/eval/run.py`: every eval question is answered with `surface="eval"`. The answer's retrieval trace (ids and titles only) gives two new per-question numbers stored in `cmap.eval_run.results`:
  - `retrieval_recall`: share of `expected_source_titles` found among the retrieved candidates.
  - `budget_survival_recall`: share found among the items kept in the prompt budget.
  - A question with no expected sources records `null` and stays out of the run mean.
- Run means of both are returned by `run_eval()`, the `evaluate` job usage, the shell summary and `GET /eval/runs`. They are computed from `results`; no column was added.
- `mean_score` (B2 formula), `prompt_hashes`, and the `0.05` gate rule are unchanged. `eval/gate.py` is untouched (gate thresholds are Step 5.5).
- `apps/brain/eval/questions.multihop.json`: six synthetic multi-hop diagnostic questions over the licensing fixture corpus. Each hop names its required evidence titles. Each result records per-hop retrieved/kept titles and per-hop recall. They load as unapproved drafts with `python -m brain.eval.run --seed`. No runtime query decomposer was added.
- `/map/eval` run table: `Retrieval recall` and `Budget survival` columns next to `Mean score` (`—` for runs older than this step).
- `answer_question` adds `retrieval_trace` to the response only when `surface="eval"`; web, Teams and MCP responses are unchanged.

## Tests

- `tests/test_eval_fixture.py::test_eval_records_retrieval_and_budget_survival_recall` (multi-hop per-hop assertion included) and `::test_recall_helpers`; whole `test_eval_fixture.py`, `test_eval_admin.py`, `test_hybrid_retrieval.py`, `test_api_auth.py` green; full brain suite green; `pnpm lint && pnpm typecheck` green.

## Production

See the #768 comment for this step: the PR, merge SHA, CI run and live state.

## Pending (not this step)

- The eval gate still has no approved questions in production. Department approvers enter them at runtime (Step 5.5). Until then the nightly gate has nothing to score, so no production recall number exists yet.
- Issue #801 (OpenRouter account guardrail blocks the embedding model) limits the vector arm of retrieval in production, so the first real recall numbers will understate retrieval until the owner changes that account setting.
