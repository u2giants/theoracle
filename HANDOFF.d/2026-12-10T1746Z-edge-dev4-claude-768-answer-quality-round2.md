---
issue: 768
status: OPEN
owner: claude session product-journey-23bb55 (edge-dev4), successor to 2026-12-09T2010Z answer-quality-fail
---

# #768 — Live answer quality, round 2: better, still failing (2026-12-10)

Successor to `HANDOFF.d/2026-12-09T2010Z-edge-dev4-claude-768-answer-quality-fail.md`,
deleted in the same commit as this file (its obligations are all carried
below; its text is in git history).

## 0. ⚠️ Business decisions only the owner can make

**Blocking (asked 2026-12-10 12:25 PM EST, not yet answered):**

1. **Remove four made-up test documents from the live Oracle?** They were
   loaded on 2026-11-10 as a proof and are now cited as company evidence.
   Removing them also erases the records of past answers that used them (33
   to 64 answers each), which cannot be undone. **Recommendation: yes,
   remove.** Blocks next step 1; any answer citing one fails the check
   outright.

**A wrong guess is recoverable:** none.

**Not part of this work and nobody is on it:** none.

**Already settled — do NOT re-ask:**
- 2026-12-09 ~2:30 PM EST and 2026-12-10 ~11:40 AM EST: Albert added
  Anthropic (Claude API) credit. It ran out once in 2.5 hours on 12-09
  because image reading in the backlog used it, not answers.
- 2026-12-09: Albert asked for Muse Ember 1.1 as a second grader.
- 2026-12-08: quality-before-price rule for any model seat (AGENTS.md).
- 2026-12-01: eval questions are approved per department; not needed here.

Put the one open question to Albert in one message before starting.

## 1. What this application is

Oracle (https://github.com/u2giants/theoracle) is POP Creations' internal
company brain. It reads email, Teams, ClickUp, meetings and documents into
Supabase Postgres (`cmap` schema), extracts entities and relations, and
answers staff questions with citations. The answering service is the Python
"brain" (https://github.com/u2giants/theoracle/tree/main/apps/brain) on
Coolify at https://oracle-brain.designflow.app (app
`uge6pfm4qapktivto4981mtg`, image pinned by `BRAIN_IMAGE_TAG`). Core endpoint:
`POST /answer`. Web front end is on Vercel.

## 2. What we set out to do, and why

Albert asked (2026-12-09) to execute section 6 of the predecessor handoff:
fix review findings #1130 and #1141, measure where expected sources are
lost, fix the main loss point, release, and re-run the Codex + Muse Ember
1.1 live check "until Codex passes 7 of 8 with ≥0.90 support". Never post
answer text on GitHub. Re-read remaining plan phases and report drift.

## 3. Current state

**Live image:** `53c693e1` (2026-12-10 11:14 AM EST). Contains everything
below except #1242.

**Shipped and live:**
- https://github.com/u2giants/theoracle/pull/1160 — closes #1130 (each
  source leads with its smallest quote under the quotes cap) and #1141
  (similarity sort only before `_fuse`).
- https://github.com/u2giants/theoracle/pull/1164 — `_load_reports` reads
  each function's newest report and the newest company report. Before, it
  read only the newest graph version, which held level-0 clusters only, so
  every answer had zero reports and global mode answered from nothing.
- By session elegant-hugle-27749e (now closed):
  https://github.com/u2giants/theoracle/pull/1173 and
  https://github.com/u2giants/theoracle/pull/1185 (named-document retrieval
  arm for curated uploads, with function scope fixed),
  https://github.com/u2giants/theoracle/pull/1187 (re-ask when output is cut
  off at the token cap; cap 8k → 16k).
- Plan STATUS and drift log: https://github.com/u2giants/theoracle/pull/1186.

**Merged, not yet live:** https://github.com/u2giants/theoracle/pull/1242
(report-build repair for https://github.com/u2giants/theoracle/issues/1165).
Session "Oracle #1165: repair failing report builds" (branch
`claude/kind-hugle-993991`) was given the all-clear to release at 12:45 PM
EST 2026-12-10. Check #1165 for its "done" comment before assuming reports
are fresh; reports served today date from 2026-11-11/12.

**Round 2 result (run 11:50 AM–12:45 PM EST 2026-12-10 on `53c693e1`):
FAIL.** Summary comment, numbers only:
https://github.com/u2giants/theoracle/issues/768#issuecomment-7595065420
- Codex (gpt-6.2-sol, medium, session `answer-quality-r2a`, same rubric):
  0 of 8 pass, excerpt-based support 53.4% (was 44.8%). Run-failing
  condition: fictional test material cited as company evidence.
- Muse Ember 1.1, pass 1: 1 of 14 (was 0 of 14). Pass 2 grading was started
  at 12:46 PM EST; results in `ember-*-r2-r2.json` on vps2, not yet read.
- API `supported_share`, 14 questions × 2 runs, 28 of 28 answered: mean
  0.659; run-to-run spread mean 0.12, max 0.50 (b1-22 global).
- Improved: reports reach every answer (1–14; was 0); no single-source and
  no zero-citation answers. Loss table over 40 expected-source slots: cited
  19 (was 11), never retrieved 14 (was 19), kept but not cited 6 (was 9),
  cut by budget 1.

**Private evidence** (answers quote company email; never in this repo): vps2
`~/oracle-answer-quality-2026-12-09/`. Round 2 files: `codex-r2-r1.json`,
`codex-r2-r2.json`, `claude-r2-r1.json`, `claude-r2-r2.json`,
`codex-brief-r2a.md`, `codex-out-r2a.md` (full grading), `claude-position.md`,
`loss-table-baseline.json`, `loss-table-r2.json`, `ember-*-r2-r1.json`.
Tools there: `run_live.py`, `rerun.sh TAG` (both lists twice, two parallel
lanes), `ember.sh FILE…`, `ember_grade.py`, `loss.py` (loss table from
`cmap.answer_trace`; env `DBURL`, `TAG`), `sum.py` (support and spread),
`release.sh FULL_SHA` (drain → wait 10 min → pin → deploy → health →
undrain, always undrains).

## 4. What did NOT work

- **Believing #1128 (quote interleave) restored quality.** Refuted live on
  12-09. The CI fixture corpus is too small to show live losses.
- **Assuming the loss was mainly the quote cap or ranking.** The largest
  single cause was reports missing from every answer (#1164). Check the
  `communities` field of a response before theorising about retrieval.
- **A rank probe run inside the brain container** (window function over all
  embedded chunks, twice per question). It ran over 10 minutes, held
  connections and helped exhaust the Supabase session pooler (15 clients;
  the brain holds 13). It was killed. Never run heavy ad-hoc SQL through the
  container or open more than one extra pooler connection.
- **Releasing `9e2a14fd`.** Its PR #1173 failed 5 brain tests on its own run
  (the new arm bypassed function scope). Caught before the pin; `c4b2b0f9`
  went out instead. Brain CI runs on PRs only, so read the PR's own run
  before bundling it; a merged commit proves nothing.
- **Waiting for `running == 0` before a release.** Long `relations` jobs
  held three releases on 12-09. Deploy after a bounded wait and rely on the
  180 s orphan requeue (precedents 12-07, 12-08, 12-09 5:00 PM EST).
- **Round 1 on `c4b2b0f9` (12-09 5:01 PM EST).** 26 of 28 answers returned
  502: Anthropic credit exhausted. Send one test question before a full run.
- **First test question after a container restart** returned 500 (FalkorDB
  "Query timed out" in `_graph_context`). It passed on retry two minutes
  later. Retry before treating it as a fault.
- **Ember via OpenRouter free endpoint:** 404 by workspace guardrail; leave
  the guardrail on and use Meta's API directly (`ember_grade.py` does).
- **My pre-grading diagnosis** ("remaining loss is only uncited sentences"):
  Codex showed it was incomplete; see §5.

## 5. Root causes and key findings

1. **Fictional fixtures are live company evidence.** Four sources created
   2026-11-10 by the Chinese live proof
   (https://github.com/u2giants/theoracle/blob/main/docs/verification/chinese/live-proof.md)
   are `map_eligible = true`, not retracted: `sample-zh-process.txt` (33
   answer traces), `teams-approval-2026-03-14.txt` (40),
   `licensing-approval-flowchart.png` (50), `licensing-approval-procedure.pdf`
   (64). The 2026-11-11/12 reports were built while they were present, so
   report findings may repeat them. Removal path:
   `retract_or_delete_source_data` in
   https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/retract.py
   (sets `retracted_at`, deletes derived rows including `cmap.answer_trace`
   rows naming the source, queues one `project` job).
2. **Citations that do not support their sentence** (Codex: b1-0 [3] [10]
   [14], b1-5 [2] [7] [12], b1-8 [3], b1-17 [9] [11], b1-10 [9]). The quote
   is verbatim from the cited chunk (`_finalize_citations`,
   https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/answer/answer.py#L784),
   but it is a fragment of a few words or drops a qualifier. There is no
   minimum quote length and no check that the quote covers the claim.
3. **Unsupported sentences stay in the answer.** `_verify_support`
   (same file, about line 564) marks them "(uncited)" or rewrites once; it
   never removes them. 2–12 per answer remain, so support cannot reach 0.90
   whatever retrieval does.
4. **Global mode (b1-22)** piles 16–37 source-level citations on a few
   sentences; none is verifiable against the named source, and support
   swung 0.50 → 1.00 between runs.
5. **Nondeterminism.** The answer seat is Anthropic; the router drops
   `temperature` and `response_format` (log line "dropping request
   parameters anthropic's API does not accept"). Spread is now mean 0.12.
6. **Still never retrieved:** 14 of 40 expected-source slots. 9 are the
   flowchart image, superseded 2026-12-08 by "Core item process chart - full
   reading"; `loss.py` still counts those as lost, so the real figure is
   about 5. The eval file still names the image.
7. **One expected point is disputed by the evidence** (b1-17: the evidence
   shows a pre-PO sample path). That is an eval-question review, not code.
8. **Abstention quality:** b1-29 names no next contact.
9. **Report builds** failed from 2026-12-03 (statement timeout; job starved
   behind the backlog). Fix merged in #1242. `constitution.py`,
   `api/onboarding.py` and `recommend/recommend.py` still read reports at the
   newest graph version only.

## 6. Exact next steps

Each in your own worktree. Release through the #768 one-at-a-time slot:
signed "Release slot claimed" comment, `release.sh`, then "Released".

1. **After Albert says yes (§0):** retract the four fixture sources with
   `retract_or_delete_source_data`, through the brain's own admin route or
   one transaction on one connection. Record the four source ids and row
   counts privately on vps2 first.
   You'll know it worked when all four show `retracted_at` set, a `project`
   job is queued, and no new answer cites them.
2. **Confirm #1242 is live and a `communities` job finished** (see #1165).
   Reports rebuilt after step 1 no longer carry fixture findings.
   You'll know it worked when `cmap.community` has 13 level-1 rows and 1
   level-2 row at the newest graph version, created after step 1.
3. **Reject weak citations** in `_finalize_citations`: drop a chunk quote
   shorter than a small word floor (start at 6 words, tune on the saved
   answers), so a bare fragment cannot count as support. Add a regression
   test in
   https://github.com/u2giants/theoracle/blob/main/apps/brain/tests/test_citation_and_parallel_map.py.
   You'll know it worked when the test fails on main and passes on the fix.
4. **Stop shipping unsupported sentences.** In `_verify_support`, after the
   one rewrite attempt, remove a factual sentence that is still unsupported
   and add its topic to `unknowns`, instead of keeping it marked
   "(uncited)". Check
   https://github.com/u2giants/theoracle/blob/main/docs/agents/11-intentional-quirks.md
   first: marking was an earlier deliberate choice (H1); record the change
   there.
   You'll know it worked when a new test shows an unsupported sentence gone
   from `answer_md` and present in `unknowns`, and `supported_share` on the
   saved questions rises above 0.90.
5. **Global mode:** cap citations per sentence and bind each to the finding
   it came from (`_global_answer`, `_finalize_global`).
   You'll know it worked when b1-22 run twice gives support within 0.10 and
   every marker names one finding's source.
6. **Abstentions name a next contact** (prompt change in the local prompt
   file under `apps/brain/brain/answer/`).
   You'll know it worked when b1-29 names a role or person to ask.
7. **Release, then re-run:** one test question first, then
   `bash rerun.sh r3` on vps2, then `python3 sum.py` (edit the glob to
   `r3`), `ember.sh`, `loss.py`, and Codex: new session name, brief modelled
   on `codex-brief-r2a.md` (it carries the unchanged rubric). Write your own
   position file before reading Codex's answer.
   You'll know it worked when Codex passes at least 7 of 8 with ≥ 0.90 mean
   verified support and the run-to-run spread is small.
8. **Post a signed, numbers-only summary on #768.** When step 7 passes,
   update the Phase 5 note in the plan STATUS
   (https://github.com/u2giants/theoracle/blob/main/plan_context_layer_and_messy_stream_brain.md),
   re-read Phases 5–9, add a drift-log line, and delete this file under the
   successor rule.

## 7. Constraints and gotchas

- Never post answer text, question text or email content on GitHub. Numbers
  and IDs only. Sign every post ("Posted by Claude chat (<worktree>, #768 …)
  on <machine>").
- A drain outlives the session: always confirm `draining: false`.
- Do not release while someone else's live run is in progress, and tell
  other #768 sessions to hold releases during yours (a restart voids a run).
- Each answer takes 100–400 s under backlog load; a 28-answer run took 55
  minutes. Runner timeout is 900 s. Use `nohup` on vps2.
- Supabase session pooler: 15 clients, brain holds 13.
- Times to Albert in EST, read from vps2 (`TZ=America/New_York date`); the
  Windows Git Bash clock label is wrong.
- `ssh vps2` drops connections intermittently ("websocket: bad handshake");
  retry, and copy scripts up rather than pasting long heredocs.
- Two brain tests fail on main and are not yours:
  `test_sorting_spend_counts_against_the_same_run_cap` (from #1162) and,
  when it flakes, `test_project_load_edges_and_select_chunks_authority`.
- Quality-before-price rule for any model seat change.

## 8. Access and environment

- `ssh vps2`: `op` CLI, `psql`, Docker host for the brain container.
- 1Password vault `vibe_coding` (references only):
  - brain token: `op://vibe_coding/4lm6bpl7bc25lqne4meumwcd2a/BRAIN_SHARED_TOKEN`
  - DB pooler: `op://vibe_coding/qcuyabwseaptvuzvtjejffi2ou/oracle_session_pooler`
  - Coolify API (`http://100.66.37.58:8000/api/v1`): `op://vibe_coding/u3aqw63jqnkmnziip3gp5hwb5m/credential`
  - Meta Muse API key: `op://vibe_coding/6e6ojstxgxu3ol4z2mgxphnjb4/credential`
- `POST /answer` headers: `x-brain-token`, `x-user-id` (admin auth id used:
  `e0968007-7276-46fb-8abd-25baa108f112`).
- Codex: `AI_CODEX_MODEL=gpt-6.2-sol ai-codex new <name> --prompt-file <brief>`
  (medium effort). It reads an absolute local file path given in the brief.

## 9. Open questions and risks

- Removing unsupported sentences (step 4) may make answers short or mostly
  "unknown". Measure covered expected points before and after, not only
  support (2026-12-10).
- Old reports may carry fixture-derived findings until a build completes
  after step 1 (2026-12-10).
- Credit: image reading drained one top-up in 2.5 hours on 12-09. If answers
  return 502, check brain logs for "credit balance" first (2026-12-10).
- The pass bar is Codex's 12-09 rubric; keep it unchanged so runs compare
  (decided 2026-12-09).
- Codex graded from supplied excerpts only; "verified" support against the
  original documents is unverifiable from the packet (2026-12-10).
