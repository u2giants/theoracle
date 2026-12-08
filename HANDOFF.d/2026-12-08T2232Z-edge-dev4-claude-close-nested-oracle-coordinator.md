---
issue: 768
status: OPEN
owner: claude/close-nested-coordinator-1208 (coordinator session on edge-dev4)
---

# HANDOFF — close-nested: Oracle coordinator tree of 2026-12-07/08 (edge-dev4, Claude)

Written 5:32 PM EST 2026-12-08 by the Claude (Opus 5.5) coordinator session on edge-dev4. That session restarted Oracle jobs 8–11 of the edge-dev3 restart index on the new machine, and added a product-journey job and a ClickUp stages + licensing job. It then closed its whole session tree. This file is the coordinator-level summary. Each child session's handoff stays authoritative for its own details; they are linked in § Child handoffs. Read those before you start a task.

Tracking issue: https://github.com/u2giants/theoracle/issues/768. Relations work: https://github.com/u2giants/theoracle/issues/993.

## 0. ⚠️ Business decisions only the owner can make

Put **all** of these to Albert in ONE message before starting work. Each has a recommendation.

**Blocking:**
1. **Is the core item process chart "Pop_Creations_Flow" POP's official intended process?** Oracle has read it as source ab2351ec. It also needs Jessica's revised diagram, ideally as the original Visio, draw.io or Lucidchart file. *Recommendation: yes, and send Jessica's file.* Blocks open task 1, the chart citation in the audit answer.
2. **Laura replaces Ilona as the licensing approver for the test questions?** *Recommendation: yes, if that matches the org today.* Blocks open task 4, question submission.

**A wrong guess is recoverable:**
3. **A $5 cap per intake/sorting run?** *Recommendation: yes.* Blocks open task 5.
4. **Did Albert start the Postgres 17 upgrade and the move to Small compute (2 GB) at 1:28 PM EST on 12-08?** No session started it. *Recommendation: confirm, so we know whether the bigger plan is intended to stay.* Nothing is blocked; it closes the database-size question.
5. **SubQ feedback:** will Albert send it to SubQ himself, or should a session email it? *Recommendation: Albert sends it.* The file is https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/subq-free-week.md, and the artifact link was given to Albert in chat.
6. **Roles for former ClickUp staff who have no staff record** (5 people besides Gina Salazar). *Recommendation: Albert names their job titles if he remembers them, otherwise leave them unnamed.* Blocks part of open task 3.

**Already settled — do NOT re-ask:**
- Gina Salazar was the Design Project Manager, department Design, and has left the company (Albert, 12-07/08).
- The quality-before-price rule is standing and has no end date. Nothing is picked for being cheaper unless a blind test shows it's at least as good. It's in the repo via PR #1059.
- SubQ was reverted off production extraction on 12-08, after a 40-passage blind test tied (PR #1053).
- Fact-pulling runs on OpenRouter's cheapest working provider, Relace, with 16 reader slots. Albert approved this directly: "move it to the cheapest provider (that works and is fast) on openrouter" and "raise fact-pulling above 8 slots if the database stays idle". A blind A/B scored Relace 25 to 14, against Z.AI (#1090, #1097). The cost is about $7 to clear the backlog, then at most about $5.6/day.
- Albert: "keep going overnight, don't stop. report in the morning" (12-07).

## 1. What this application is

Oracle (repo https://github.com/u2giants/theoracle) is POP Creations' company "brain". It reads email, Teams, ClickUp, DesignFlow (PLM) and ERP order history. It extracts entities and relations into Postgres (Supabase) plus a graph, and answers business questions with citations. The brain service runs on Coolify at https://oracle-brain.designflow.app (health: `/health`). The web app (company map, `/map/flows` journey view, `/map/eval`) runs on Vercel. Releases go one at a time through a release slot coordinated in comments on #768: drain, redeploy, check health, undrain.

## 2. What this session tree set out to do

Albert wiped edge-dev3 and rebuilt it as Windows edge-dev4. The restart index https://github.com/popcre/ai-devops/blob/main/HANDOFF.d/2026-12-06T2025Z-edge-dev3-claude-windows-restart-index.md lists 22 jobs. This tree ran:
- Job 8: #768 failed reads, citing the process chart, the 24-hour collection check.
- Job 9: #768 test questions, approver note, proofs.
- Job 10: #993/#992 relations back to OpenAI batch.
- Job 11: the SubQ bake-off rerun.
- Product journey: un-pause the ERP import, then trace a product from idea to shipment.
- ClickUp stages + per-item licensing: gaps 3 and 6 of the product trace at https://github.com/u2giants/theoracle/issues/768#issuecomment-7503869503.

Job 1 (edge-dev4 runners) was started and then stood down, because another coordinator already owned it. **Jobs 2–7 and 12–22 were not touched by this tree.** They remain as described in the restart index; check each one's issue for progress before starting it, since other sessions may have picked some up (for example, a Factory Approvals #7070 session exists).

## 3. Current state (verified 5:13–5:32 PM EST 2026-12-08)

- Brain health is `{"ok":true,"db":true,"graph":true}` (last checked 5:13 PM EST). The release slot is free.
- Every child session is closed, with its branches merged and deleted and its worktrees clean. No claims or locks are held.
- **Landed and verified (merged; live where released):**
  - Reading/linking: #1036, #1044, #1045, #1051, #1057, #1060, #1062, #1068, #1078, #1082, #1100 (tests only).
  - Startup and outage fixes: #1038 (map browser test), #1040, #1041, #1042, #1043.
  - ClickUp: #1037, #1058 (30-minute catalog cache; page times went from 15–30 min to about 2 min).
  - Sorting/intake: #1035, #1046, #1047, #1048, #1049, #1052, #1054, #1080 (flex sorting), #1090 (Relace), #1097 (16 readers).
  - Relations: #1005, #1065 (batches survive restarts), #1083, #1094, #1107 (thread relations on flex).
  - SubQ: #1028, #1053, #1055, #1059, #1067.
  - Handoffs: #1112, #1113, #1114.
- **Outcomes:**
  - All 991 process-chart mentions are linked (were 0). Overall, 84,983 more mentions are linked; about 1.01 M remain unlinked.
  - ClickUp re-projection is done: 115,019 status steps on the new mapping, 58,277 with a journey stage, 0 on the old labels. The snapshot was refreshed at 1:31 PM EST.
  - Licensing import is done: all 3,035 DesignFlow items, and 3,031 of 3,031 unique item numbers linked to their product. It reruns every 6 h.
  - 56 of 744 ordered items now trace end to end from Oracle's own records (they were 43).
  - Fact-pulling runs at about 1,800/h (was about 250/h). Email/Teams unread was 24% (6,621 of 27,204) at 5:08 PM EST.
  - The audit question now answers in about 3 minutes, but it doesn't cite the chart yet (see §0 item 1).
- The 21 draft test questions are **not** on GitHub, because they quote company email. They're kept on edge-dev4 only: `ai-private\oracle-768\768-question-drafts.json` in Albert's Windows user-profile folder, with `768-question-drafts.bak-0410.json` next to it. They were verified identical to the originals: 21 questions across 5 departments. If the next session runs on another machine, it must fetch them from edge-dev4.

## 4. What did NOT work (tree-level)

- **Overnight releases every 30–40 minutes.** Each restart dropped in-flight OpenAI batch work and paid for it twice, and email-thread relations produced nothing from 4:40 AM to about 5 PM EST. Fixed by #1065 (remember sent batches) and #1107 (threads on flex). Lesson: bundle releases, one restart per window.
- **2:17–3:43 AM EST brain outage.** A startup recompute timed out on the disk-starved database and crash-looped. Rolling back wouldn't have helped, because the old image runs the same step. Fixed forward with #1040/#1041; #1042 marked 10 constraints NOT VALID.
- **The HNSW index rebuild** ran out of memory on the 1 GB database and stalled at 22%, so it was dropped. An IVFFlat index built instead (finished 12:58 PM EST).
- **Child "background waiters" often didn't wake their sessions.** Several green PRs sat unmerged until the coordinator nudged. Lesson: verify PR state against GitHub, don't trust "waiter armed".
- **Cutting reader slots overnight** needed a restart, and restarts were then 30–60 min, so it was skipped in favour of a priority-claim code fix (#1044/#1045).

## 5. Root causes and key findings

- Until the 1:28 PM EST upgrade on 12-08, the database was disk-bound: 1 GB memory, every query waiting on DataFileRead. Most of the slowness came from there. It now has shared_buffers 4 GB on Postgres 17.6.
- 9,349 waiting email/Teams conversations had no readable text and blocked the sorting queue; fixed by #1046.
- OpenAI batch can sit an hour or more before it starts. Flex costs the same per request and returns within minutes.

## 6. Open tasks (one nested session each; order = dependency order)

Each task's details are in the named child handoff. Start every task fresh from `main` of u2giants/theoracle.

1. **Chart citation in the audit answer.** After §0 items 1 and 2: set source ab2351ec to authoritative/ideal_policy, or ingest Jessica's diagram and confirm it supersedes ab2351ec. Then ask the PPS audit question with a 900 s client timeout. *Done when* the answer cites the chart, names Gina's role (Design Project Manager), describes fail → re-sampling → PPS Audit, and the proof is posted on #768. Details: reading handoff. **after:** owner answer.
2. **24-hour collection check.** After 10:03 PM EST 2026-12-08, run the read-only collection SQL in reading handoff §4B. *Done when* PASS or FAIL with counts is posted on #768. Time-gated, no dependencies.
3. **ClickUp role roll-up proof and email/Teams read-failure re-measure.** Run the actors_only process-project refresh if needed, then the role-count query in reading handoff §4C, then measure the read-failure rate after today's releases. *Done when* role counts (Gina's steps under Design Project Manager, person id kept) and the failure rate are posted on #768.
4. **Submit the 21 test questions.** Once email/Teams unread is under 2% (it was 24% at 5:08 PM EST; at about 1,800/h, expect it within hours): POST the drafts from the edge-dev4 file above, export and retire the old 45 through app routes, and tell Albert the approver note can go out. *Done when* the new set shows on `/map/eval` and counts are posted on #768. Details: test-questions handoff. **after:** §0 item 2.
5. **$5 per-run intake cap.** Implement it if Albert says yes. *Done when* the cap is live, or Albert declines. **after:** §0 item 3.
6. **Eval follow-ups:** recall scoring on #546 once 1 question is approved; the Haiku batch proof note; the authority-rule conflict proof; the SubQ feedback entry from 4:05 AM EST 12-08. Details: test-questions handoff. **after:** task 4 for the first two.
7. **Thread relations at steady volume.** In https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/extract/relations.py, make the flex path coalesce 10–20 jobs (keep 400 for batch only). Add a test, open a PR, release. *Done when* at least 100 threads gain relations rows within 60 min of release, posted on #993, and #993 closed. Details: relations handoff. Needs a release slot.
8. **SubQ free-week expiry.** After Sun 2026-12-13 11:59 PM EST, remove the free-week rule. Details: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-08T1835Z-edge-dev4-claude-subq-free-week-expiry.md

Tasks 2, 3 and 7 can run in parallel now. Tasks 2 and 3 only read and post; task 7 needs the release slot, so coordinate on #768.

## Child handoffs (authoritative details — do not edit)

- Reading (job 8): https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-08T2207Z-edge-dev4-claude-768-job8-reading.md
- Test questions (job 9): https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-08T2210Z-edge-dev4-claude-768-test-questions-and-pipeline-speed.md
- Relations (job 10): https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-08T2230Z-edge-dev4-claude-993-relations-flex-throughput.md
- SubQ (job 11): https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-08T1835Z-edge-dev4-claude-subq-free-week-expiry.md
- ClickUp content recovery (another session, Codex): https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-08T1915Z-edge-dev4-codex-clickup-content.md

## Tree closed

| Session | Final state | Branch |
|---|---|---|
| Oracle #768 reading (job 8) | closed, verified | merged + deleted; worktree clean |
| Oracle #768 test questions (job 9) | closed, verified | merged + deleted; worktree clean |
| Oracle #993/#992 relations (job 10) | closed, verified | merged + deleted; #992 and shared-db#7499 closed |
| Oracle SubQ bake-off (job 11) + fork | closed | merged |
| Product journey (ERP un-paused) | closed | #1038 merged |
| ClickUp stages + licensing | closed; gaps 3 and 6 done | #1058 merged |
| Job 1 edge-dev4 runners | stood down (another coordinator owns it) | n/a |

## 7. Constraints and gotchas

- One release at a time: take the slot in a #768 comment, and bundle merged fixes into a single restart.
- Never trust a child's "waiter armed": check PR and deploy state on GitHub and the health URL yourself.
- Before any expensive model change, apply the quality-before-price rule (blind test).
- Never put the test-question drafts or email text on GitHub.
- Show all times in EST.

## 8. Access and environment

- `gh` is authenticated as u2giants on edge-dev4. Supabase and Coolify access is as documented in the repo's AGENTS.md.
- Secrets are in 1Password vault `vibe_coding`; never use values.
- Repo checkout on edge-dev4: Oracle under the D: repos folder (`oracle`). Use worktrees per task.

## 9. Open questions and risks

- About 1.01 M entity mentions are still unlinked. Linking now has its own worker (#1051). Watch whether the backlog shrinks steadily.
- The bigger database plan's intent is unconfirmed (§0 item 4). If it reverts to 1 GB, expect the disk-bound behaviour again.
- Two migration files share number 063. Both are idempotent and run in order, so this is noted, not broken (relations session, 12-08).
