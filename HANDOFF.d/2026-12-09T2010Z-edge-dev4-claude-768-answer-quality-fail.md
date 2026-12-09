---
issue: 768
status: OPEN
owner: claude session ecstatic-chatelet-a0cf71 (edge-dev4), #768 task 7 follow-on
---

# #768 — Live answer quality fails three independent checks (2026-12-09)

## 0. ⚠️ Business decisions only the owner can make

None. Nothing in this workstream needs Albert. Fixing answer quality is in
scope for #768 and he has already been told the result. Technical choices
(retrieval tuning, quote caps, model seats) belong to the AI.

Already settled, so do NOT re-ask:
- 2026-12-09 ~2:30 PM EST: Albert added credit to the Anthropic API account
  and the OpenAI org. Oracle answers again.
- 2026-12-09: Albert asked for Muse Ember 1.1 to be tested. It was used as a
  third grader through Meta's own API.
- 2026-12-01: eval questions are approved per department (plan "Owner
  rulings"). Not needed for this fix.

## 1. What this application is

Oracle ("theoracle", repo https://github.com/u2giants/theoracle) is POP
Creations' internal company brain. It ingests email, Teams, ClickUp, meetings
and documents into Supabase Postgres (`cmap` schema), extracts entities and
relations, and answers staff questions with citations. The answering service
is the Python "brain" in
https://github.com/u2giants/theoracle/tree/main/apps/brain, deployed on Coolify
at https://oracle-brain.designflow.app (Coolify app
`uge6pfm4qapktivto4981mtg`, image tag pinned by `BRAIN_IMAGE_TAG`). The core
endpoint is `POST /answer`. The web front end is on Vercel.

## 2. What we set out to do, and why

Albert asked: "you and /ask-codex 6.2-sol medium do independent live checks
of answer quality", later adding Muse Ember 1.1. The trigger was #1118, which
capped the QUOTES tier at about 1,050 tokens (12000 × 0.35 × 0.25). That cap
starved every source but the top one: the eval mean fell to 0.149, and a real
user question dropped from about 0.52 to 0.30 supported share. PR #1128
(https://github.com/u2giants/theoracle/pull/1128, merged `9c5c2fa4`)
interleaves quotes by source in `_quotes_for`. The check was meant to prove
quality had recovered live.

## 3. Current state

- **Live result: FAIL on all three checks.** Run 2026-12-09 2:35–2:55 PM EST
  against the live image built from `80266829` (includes #1128, #1120, #1140).
  Questions come from
  https://github.com/u2giants/theoracle/blob/main/apps/brain/eval/questions.b1.json
  (30 questions, each with `expected_points` and `expected_source_titles`).
  - **Codex** (gpt-6.2-sol, medium, session `answer-quality-live`): ran its
    own 8 questions (indices 0, 3, 5, 8, 10, 17, 22, 29) against a rubric it
    fixed before seeing any answer. 0 of 8 passed. Mean verified support was
    44.8% against a 90% bar. It also found run-failing faults: single-source
    collapse on b1-17, and citations that do not support their sentence on
    b1-3 [4], b1-5 [13] and b1-8 [4]. b1-10 (local) and b1-22 (global)
    returned zero citations.
  - **Claude**: graded its own 6 questions (0, 4, 10, 13, 17, 22). 1 of 6
    passed (b1-10). `supported_share` ran 0.11 to 0.82. b1-4 cited one
    non-expected source only. b1-17 claimed no packaging SOP exists, although
    `SOP_Packaging_creating___saving.pdf` is in the corpus (Codex's b1-5
    cited it).
  - **Muse Ember 1.1** (Meta API model `muse-ember-1.1`): 0 of 14 passed, the
    strictest of the three.
  - Summary comment, no answer text:
    https://github.com/u2giants/theoracle/issues/768#issuecomment-7563921490
- **Nondeterminism.** The same question in the same mode varies widely. b1-0
  in local mode scored 0.22 support in one run and 0.74 in the next. b1-10
  produced 0 citations in one run and 15 in another.
- **Raw evidence** is kept private, outside the public repo, because answers
  quote company email. It is on vps2 at `~/oracle-answer-quality-2026-12-09/`
  (`ssh vps2`) and holds:
  - the runner `run_live.py` and the Ember grader `ember_grade.py`
  - both question lists
  - raw answers `codex-live.json` and `claude-live.json`
  - Ember grades `ember-*.json`
  - Codex rubric and grading `codex-out-1.md` and `codex-out-2.md`
  - Claude's prior position
- **No code changed in this workstream.** This handoff is the only commit,
  on branch `docs/768-answer-quality-handoff`.
- **Open review finding #1130**
  (https://github.com/u2giants/theoracle/issues/1130), Blocking, on #1128.
  The interleave happens before `_assemble_context` applies the token cap, so
  a source whose first quote is too big loses all its quotes even when a
  smaller one would fit. The fix is to admit one fitting quote per
  unrepresented source before admitting repeat quotes, plus a regression test
  that applies the cap.
- **Open review finding #1141**
  (https://github.com/u2giants/theoracle/issues/1141), Blocking, on #1140.
  The vector-hit sort runs before the vector-only early return, which makes a
  scoring test flaky. Move the sort to just before `_fuse`.

## 4. What did NOT work

- **Claude's position that #1128 restored quality.** It was refuted live.
  The CI fixture went green, but the fixture corpus is tiny and does not show
  live retrieval losses.
- **The first live attempt (about 12:30 PM EST).** It returned 502 on every
  question because both providers were out of credit. Anthropic gave 400
  "credit balance is too low" and OpenAI gave 429. Credit is fixed now.
- **Ember through OpenRouter (`meta/muse-ember-1.1:free`).** It returned 404
  because the OpenRouter workspace guardrail blocks free endpoints, which may
  log prompts. Leave that guardrail on: it protects company data. The paid
  non-free OpenRouter id does not exist. Use Meta's API directly
  (`https://api.meta.ai/v1/chat/completions`, model `muse-ember-1.1`).
- **Gotchas in `ember_grade.py`.** `questions.b1.json` is
  `{"questions":[...]}`, not a bare list. The answer text is in `answer_md`,
  not `answer`.

## 5. Root causes and key findings

The failure is mostly **retrieval and selection**, not only the quote cap:

1. **Expected sources never reach the answer.** The flowchart PNG
   (`1779386018838-Pop_Creations_Flow_12112025__1_.png`), packaging/artwork
   SOPs and `transcript-Book_report_overview.txt` are rarely cited. Instead
   the model leans on "Authoritative Design & Licensing Process Walkthrough"
   and "Core item process chart - full reading", which crowd out the rest.
   Codex flagged ranking that puts process documents ahead of transcripts and
   shared function filters on both retrieval arms (`answer.py` around
   1364–1370, 1495–1501 and 2293–2311 at the time of review).
2. **Quote cap (#1130).** A source can still be skipped entirely.
3. **Uncited sentences.** Many answers mark sentences "(uncited)". Some
   answers (b1-10 and b1-22 in Codex's run) carry zero citations, which means
   evidence was dropped before the citation stage.
4. **Global mode (b1-22, Codex run)** returned no answer to a question that
   has an expected answer.
5. **Citation attribution.** Local citation checks match a quote anywhere in
   the assembled evidence, so a repeated phrase can pass under the wrong
   passage. A quote that is real but irrelevant still counts as "supported".
6. Codex also listed this but it was not observed: retrieval drops a whole
   passage if any linked fact has expired.
7. **Parallel change.** #1147 (merged `e9ce003a`) split Muse Ember 1.1 sub-seats
   inside the brain. Check whether any answer-path seat changed models
   between runs before attributing a quality change to retrieval.

## 6. Exact next steps

Run them in order, each in your own worktree. Release through the #768
one-at-a-time slot: post a signed slot comment, drain, pin `BRAIN_IMAGE_TAG`,
deploy, check health, undrain, then post "Released".

1. **Fix #1130 and #1141** with the smallest change and regression tests.
   Merge them.
   You'll know it worked when brain tests pass and the new cap test shows
   every source with a fitting quote surviving.
2. **Measure where evidence is lost**, using live `cmap.answer_trace` (keyed
   by `trace_id` from each `/answer` response) and the eval's
   `retrieval_recall` and `budget_survival_recall`. For the 14 saved
   questions, decide per expected source whether it was not retrieved, was
   retrieved but cut by the budget, or survived but was not cited.
   You'll know it worked when you have a table of the three loss points per
   question, kept private on vps2.
3. **Fix the dominant loss point** from step 2. Likely candidates are:
   - diversity across source types in ranking (transcripts and SOPs beside
     process docs)
   - a per-source floor in context assembly
   - why global mode returns empty
   You'll know it worked when the CI eval passes and a new test reproduces
   the lost-source case.
4. **Release, then re-run the same live check.** Use the runner and question
   lists from the vps2 folder. Re-run Codex grading (new session name, same
   rubric in `codex-out-1.md`) and Ember grading (`ember_grade.py` on vps2:
   it needs env `ORK` holding the Meta key, loaded with `op read` inside the
   command). Run every question twice to expose the nondeterminism.
   You'll know it worked when Codex passes at least 7 of 8 with ≥ 0.90 mean
   verified support, and the run-to-run spread is small.
5. Post a signed summary on #768 with numbers only, no answer text, then
   delete this file under the successor rule.

**Drift for downstream plan phases.** In
https://github.com/u2giants/theoracle/blob/main/plan_context_layer_and_messy_stream_brain.md,
Phase 5 (steps 5.1–5.5: hybrid retrieval, answer trace, eval recall) is
marked done, but live answer quality fails. The next session must re-read
every remaining phase through plan-end and record in STATUS that the live
answer proof for Phase 5 failed on 2026-12-09. When step 4 passes, do the
same re-read and report any drift.

## 7. Constraints and gotchas

- Never post answer text, test-question text or email content on GitHub. It
  is a public repo. Post numbers and IDs only.
- Sign every GitHub post, for example "Posted by Claude chat (<worktree>,
  #768 …) on <machine>".
- Release one at a time through the #768 slot comment. A drain outlives the
  session, so always undrain. Orphaned running jobs requeue after 180 s
  (owner-approved).
- Use the quality-before-price rule for any model seat change.
- Each answer takes 50–170 s and the runner timeout is 900 s. Run batches in
  the background on vps2 with `nohup`.
- Times to Albert are in EST. Use `TZ=America/New_York date` on vps2,
  because the Windows Git Bash `TZ` gives GMT.
- `ssh vps2` prints harmless "bind 8787" port-forward warnings. Filter them
  out.

## 8. Access and environment

- `ssh vps2` has the `op` CLI and `psql`. `ssh coolify` reaches the Docker
  host.
- 1Password vault `vibe_coding` (references only):
  - brain token: `op://vibe_coding/4lm6bpl7bc25lqne4meumwcd2a/BRAIN_SHARED_TOKEN`
  - DB pooler: `op://vibe_coding/qcuyabwseaptvuzvtjejffi2ou/oracle_session_pooler`
  - Coolify API (`http://100.66.37.58:8000/api/v1`):
    `op://vibe_coding/u3aqw63jqnkmnziip3gp5hwb5m/credential`
  - Meta Muse API key: `op://vibe_coding/6e6ojstxgxu3ol4z2mgxphnjb4/credential`
- `POST /answer` needs headers `x-brain-token` and `x-user-id`, the auth id
  of an active employee. The admin id used here was
  `e0968007-7276-46fb-8abd-25baa108f112`.
- Codex is available through `ai-codex` (set `AI_CODEX_MODEL=gpt-6.2-sol`).
  Muse through `ai-muse`.

## 9. Open questions and risks

- How large is the nondeterminism? Possible causes: retrieval ties
  (#1141-style UUID ordering), model temperature, or seat changes. Unmeasured
  (2026-12-09).
- The real-user baseline from before #1118 is thin. Only one repeated
  question hash (`1a6fd3b3`) has before and after values in
  `cmap.answer_trace`.
- The pass bar used was Codex's rubric (decided 2026-12-09). Keep the same bar
  for the re-check so results compare.
