---
summary: "Oracle retrieval still drops expected sources before the answer model; frozen Q1–Q9 and a Claude vs Muse Ember 1.1 side-by-side are unrun."
kind: handoff
status: OPEN
read-when: "Fixing Oracle answer retrieval/selection quality, or re-running the frozen Q1–Q9 / Muse Ember 1.1 comparison."
issue: 768
owner: claude/768-retrieval-drops-sources
---

# Oracle retrieval drops expected sources

## 0. Owner decisions

No decision pending. Switching the production answer model (Anthropic Claude API today) is Albert's business decision. A comparison may recommend a switch but must not make it.

## 1. Application

The Oracle answers POP Creations staff questions from the company map. It searches stored passages, picks which ones fit the answer budget, and asks the answer model (Anthropic Claude API) to answer with citations. Visibility rules decide which staff may see restricted ClickUp content.

## 2. Goal

Make the right documents reach the answer model every time. Live grading shows they are often lost before the answer step, and the same question varies widely between runs.

## 3. Current state

- Done: the vector-search ranking fix (vector hits ranked by similarity, not by search-arm order) is merged in [#1140](https://github.com/u2giants/theoracle/pull/1140) with its test fix in [#1142](https://github.com/u2giants/theoracle/pull/1142). It is live in the brain build from 001ffd99 onward. The Q4 cross-source question went from 0 to 7 of 13 citations from its target. The unauthorized probe leaked nothing. Receipts are #768 comments 7559558884 and 7560843565.
- Not done: the live b1 grading posted on [#768](https://github.com/u2giants/theoracle/issues/768) on 2026-12-09 at 2:56 PM EST found Claude passing 1 of 6, the Codex rubric 0 of 8, and Muse Ember 1.1 (Meta API) 0 of 14. That comment says retrieval and selection lose expected sources before the quote stage.
- Not run: the frozen Q1–Q9 wordings, which exist only privately on edge-dev, and a same-context Claude vs Muse Ember 1.1 comparison.

## 4. Attempts that did not work

- Running the frozen Q1–Q9 from edge-dev4: SSH to edge-dev was refused. Stand-in questions were used instead.
- The first live runs got 502s on 2026-12-09 from about 12:10 PM EST. The Anthropic (Claude API) credit had run out; Albert topped it up.
- One control run failed with a 502 because another session redeployed the brain mid-run. A rerun passed.
- The vector-rank fix did not help two control questions. Their target chunks never become candidates because function routing (C4 scoping) excludes them.

## 5. Root causes and key findings

All in [answer.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/answer/answer.py):

- The lexical arms (fts_en, fts_simple, top 10 each) in `_select_chunks` get filled by long rag_only chunks, because ts_rank_cd has no IDF weighting.
- Function routing plus `FUNCTION_WEIGHT_FLOOR` can exclude the correct target entirely. Check routing; do not lower the floor as a shortcut.
- Global mode (b1-10, b1-22) returned no citations.
- The source of the run-to-run variance is unknown. Suspects: routing, planner, ties, and the budget in `_fuse` and `_assemble_context`.
- `cmap.answer_trace` shows, per stage, where a source drops: candidates, fused rank, kept in budget, cited.

## 6. Exact next steps

1. Search fix session: run the prompt in section 10 (A).
2. Edge-dev session: run the prompt in section 10 (B). It is independent and measurement only.
3. Post aggregate before/after numbers on #768.

## 7. Constraints

- Never weaken ClickUp ACLs, source visibility, or C4 scoping. The leak count must stay 0.
- The production database is read-only.
- Secrets come only from 1Password vibe_coding through op_run. The brain token is in the item holding the BRAIN_SHARED_TOKEN field.
- Run live calls sequentially (max_workers=1).
- Git, PRs, GitHub, and chat get aggregate counts only: never titles, people, emails, URLs, or excerpts.
- Deploy through the release-slot convention on #768: claim, drain, pin BRAIN_IMAGE_TAG, deploy, health, undrain, post Released. Drains have timed out with long relations jobs in flight.

## 8. Access

- Coolify API over the tailnet, version 4.7.10. Set env vars with PATCH /applications/{uuid}/envs. Deploy with POST /deploy?uuid=... (GET is rejected).
- Brain calls send the x-brain-token and x-user-id headers. The user id is an auth_user_id that maps to an employee via public.employee_identities.
- Supabase MCP is available for read-only SQL.

## 9. Open questions and risks

- Expected sources for the b1 set live in questions.b1.json, kept privately on edge-dev4.
- Other sessions deploy the brain often. Re-check the live tag before measuring.

## 10. Prompts

(A) Search fix: "Work in u2giants/theoracle on a fresh worktree from origin/main; coordinate on #768. Read this handoff and the #768 b1 grading comment (2026-12-09 2:56 PM EST). For each failing b1 question, run sequentially as the authorized non-admin caller, twice each, and use cmap.answer_trace to find the stage where each expected source drops. Fix one cause at a time with the smallest change and a unit test in apps/brain/tests/. PR, merge, and deploy via the release slot. Re-run b1 plus the unauthorized probe after each deploy. Done when the b1 pass rate and support clearly improve, variance is low, leaks are 0, and a before/after aggregate is posted on #768."

(B) Edge-dev measurement: "On edge-dev, re-run the frozen Q1–Q9 against the live Oracle, with leak probes. Then send each question's identical assembled context to Muse Ember 1.1 (access via 1Password vibe_coding using op_run; if it is missing, report Blocked and do not substitute another Muse model). Do not change the production model. Post an aggregate per-question comparison on #768 with a plain recommendation for Albert."
