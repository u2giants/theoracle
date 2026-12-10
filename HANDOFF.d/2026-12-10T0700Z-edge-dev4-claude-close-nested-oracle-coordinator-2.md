---
issue: 768
status: OPEN
owner: claude/elated-bartik-5a547c (coordinator session on edge-dev4)
---

# HANDOFF — close-nested: Oracle coordinator tree of 2026-12-08/10 (edge-dev4, Claude)

Written about 2:00 AM EST 2026-12-10 by the Claude (Opus 5.5) coordinator on edge-dev4. It ran the open tasks of the previous coordinator handoff (`2026-12-08T2232Z-edge-dev4-claude-close-nested-oracle-coordinator.md`, retired in this PR under the successor rule; every open item it had is carried forward below or proven done). It then closed its whole session tree. Each child handoff linked in § Child handoffs is authoritative for its own details. Read the relevant one before starting a task.

Tracking issue: https://github.com/u2giants/theoracle/issues/768

## 0. ⚠️ Business decisions only the owner can make

Put **all** of these to Albert in ONE message before starting work. Each has a recommendation.

**A wrong guess is recoverable:**
1. **Should Oracle keep reading images in ClickUp attachments?** The brain's Anthropic key was replaced on 12-09 around 5:24 PM EST with a Haiku-only key, so image reading (it uses Sonnet) is effectively off. While it was on, it cost about $4 per 2.5 hours. *Recommendation: leave it off until the brain-crash fix (task 1) is live, then turn it on with a daily cap.* Nothing else is blocked; answers still work.
2. **Does another app share Oracle's Anthropic key?** About $5.30 of Sonnet batch spend between 2:30 and 5:00 PM EST on 12-09 could not be traced to Oracle. *Recommendation: if another app used that key, give it its own key.* Proof: https://github.com/u2giants/theoracle/issues/768#issuecomment-7567828379

**Waiting on someone else (not a question):**
- Jessica is drawing a new core-process chart to replace "Pop_Creations_Flow" (Albert, 12-09). Task 7 waits on it.

**Already settled — do NOT re-ask:**
- Ilona stays the licensing approver for the test questions, for now (Albert, 12-09: "maybe in the future, but for now, leave ilona").
- The $5 per-run intake cap is approved and live, counting sorting spend (Albert, 12-09; #1162, proven on #768).
- The SubQ feedback has already been sent by Albert (12-09, recorded in #1161).
- All earlier settled items in the retired coordinator handoff still stand: the quality-before-price rule; Gina Salazar's role; Relace for fact-pulling; "keep going overnight".

## 1. What this application is

Oracle (https://github.com/u2giants/theoracle) is POP Creations' company "brain". It reads email, Teams, ClickUp, DesignFlow (PLM) and ERP order history, extracts entities and relations into Postgres (Supabase) plus a graph, and answers business questions with citations. The Python brain service runs on Coolify (app `uge6pfm4qapktivto4981mtg`) at https://oracle-brain.designflow.app; health is `/health` and should return `{"ok":true,"db":true,"graph":true}`. The web app (company map, `/map/eval`) runs on Vercel.

**Release protocol:** one release at a time. Claim the slot with a signed comment on #768, drain the brain (pause new jobs and wait for running ones), deploy, check health, undrain, then post "Released <image>" on #768. Bundle merged fixes into one restart.

## 2. What this session tree set out to do

Run the 8 open tasks of the previous coordinator handoff: chart citation, the 24-hour collection check, the ClickUp roles proof, submitting the 21 test questions, the $5 intake cap, eval follow-ups, thread relations, and the SubQ expiry. Along the way the tree fixed a series of live incidents: a release deadlock, a revoked Anthropic key, stranded sources, a large-file crash, linking jobs that ran over 20 minutes, and two brain crashes.

## 3. Current state (verified 1:20–2:00 AM EST 2026-12-10)

- Brain health is ok. The live image is `25a58745` (#1225), released 1:46 AM EST. The release slot is free. Relations workers are 8 (`BRAIN_RELATIONS_WORKERS`).
- Every child session is closed; no claims or locks are held.
- **Landed and verified (merged; live where released):**
  - Collection: #1129, #1217 (30-minute delta cadence), proof PASS for gaps (#768 comment 7575791464); handoff #1221.
  - Relations/linking: #1125 (thread relations on flex, #993 closed), #1199 (healer priority), #1220 (bundle ≤ 8 windows), #1222 (one 8-window slice per job; linking about 6× faster, 1,844 relation rows/h vs 63), #1225 (orphan sweep on its own thread, proven live).
  - Stability: #1174 (window cap; classify_extract no longer starved), #1214 (large-file crash; 4 files set aside), #1128 (brain tests).
  - Roles: #1126, #1133, #1135, #1150 (four former staff applied on 17,288 steps).
  - Intake cap: #1162, #1230 (proven live, handoff retired).
  - Answers/authority: #1170, #1177, #1195, #1196, #1173, #1185, #1187, #1186.
  - Eval/SubQ: #1161, #1172, #1229. Handoffs: #1227, #1231.
- **Email/Teams unread** (what blocks the test questions) is 10.0% (3,020) at 1:47 AM EST. It was 22.7% at 4:34 PM EST 12-09. 2,697 of the unread are queued for linking. Eight very long threads at the front of the queue were expected to clear by about 2:30 AM EST; after that, small items move faster.
- **Two brain crashes** (about 9:10 PM and 12:25 AM EST) happened while readers pulled about 715 MB of ClickUp images/PDFs in a few minutes. A memory kill is suspected but unproven. See task 1.
- A staff member's name appeared in a #768 comment (issuecomment-7566550829). It was removed at 1:48 AM EST, but GitHub's edit history still shows it. See task 9.

## 4. What did NOT work (tree-level)

- **Releasing into a busy brain.** Three releases aborted because relations-only jobs never drained. Ruled once: deploy over relations-only jobs; the orphan sweep requeues them (now on its own thread, #1225).
- **Releases without a slot claim.** A collision with another session's release (00942a99) rolled back #1204; re-released at 8:24 PM EST 12-09. A 9:26 PM drain had no claim. Always claim on #768 first.
- **Loosening the collection bar.** The first 24-hour check failed (18 of 40 deltas). The fix was structural (#1217), not a looser threshold.
- **Raising relations workers 8 → 12** was held after the 12:25 AM crash. Don't raise them until task 1 is done.
- **Children's background waiters** often didn't wake them; a green PR (#1225) sat unmerged for about 40 min. Check PR state on GitHub yourself.
- The 1Password lookup needs the vault's UUID, not the name `vibe_coding`.

## 5. Root causes and key findings

- Unread falls slowly because a conversation only counts as read once all its linking is done, and linking is the bottleneck (8 workers).
- Long meeting threads made relations jobs run over 20 minutes; slicing to 8 windows per job (#1222) fixed it.
- The orphan sweep (requeues jobs after a restart) used to wait behind the main worker's first long job; #1225 fixed that.
- Coolify sets no memory limit on the brain container, so a host out-of-memory kill is the leading crash theory.

## 6. Open tasks (one nested session each; order = priority, dependencies marked)

Start every task fresh from `main` of u2giants/theoracle unless noted.

1. **Find and fix the brain crashes.** Follow steps 2–5 of https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T0538Z-edge-dev4-claude-768-brain-crashes.md: get the real container exit reason (Coolify API, container inspect, or host logs), fix the cause with the smallest change (e.g. bound attachment size or concurrent attachment memory), and release through the #768 slot. *Done when* the cause is proven, the fix is live, and 2 hours of normal ClickUp attachment load pass with no crash, posted on #768. Needs the release slot. No dependencies.
2. **24-hour collection PASS.** After 11:41 AM EST 2026-12-10, run the read-only check in https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T0251Z-edge-dev4-claude-768-collection-cadence.md. *Done when* a PASS (or a FAIL with counts and the cause) is posted on #768 and that handoff is retired. Time-gated.
3. **Raise relations workers 8 → 12.** **after:** task 1. Change `BRAIN_RELATIONS_WORKERS` through the release path, then watch for 1 hour. *Done when* there are no crashes, no relations jobs over 20 minutes, and the unread rate falls faster, posted on #768.
4. **Submit the 21 test questions.** Follow https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T0655Z-edge-dev4-claude-768-test-questions-ready-to-submit.md. It must run on **edge-dev4**, because the drafts are private there and must never go on GitHub. When email/Teams unread is under 2%, run the prepared submit script, then export and retire the old 45 through the admin routes. *Done when* 21 are live on `/map/eval`, 0 old ones are live, counts are posted on #768, and Albert is told the approver note can go out. Time-gated on unread.
5. **Eval recall scoring and Haiku batch note.** Follow https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T0650Z-edge-dev4-claude-768-eval-recall-and-haiku-batch.md. **after:** task 4, plus at least 1 question approved by a department approver. *Done when* signed counts are posted on #546 (https://github.com/u2giants/theoracle/issues/546) and the counts-only batch note is merged.
6. **DesignFlow licensing sync scheduling.** Follow https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-09T2241Z-edge-dev4-claude-768-licensing-sync-scheduling.md: let the scheduled-sync checks queue even while the main lane is busy, add a test, and release. *Done when* a licensing sync runs live and more than 0 licensing chunks are tagged, posted on #768. Needs the release slot. No dependencies.
7. **Chart citation in the audit answer.** **after:** Jessica's new chart reaches Oracle (§0). Details: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-06T1925Z-edge-dev3-claude-768-process-chart-reading.md and https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-08T2207Z-edge-dev4-claude-768-job8-reading.md. *Done when* the PPS audit answer cites the new chart, posted on #768.
8. **SubQ free-week rule removal.** After Sun 2026-12-13 11:59 PM EST. Follow https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-08T1835Z-edge-dev4-claude-subq-free-week-expiry.md.
9. **Clear a staff name from #768 comment edit history.** On https://github.com/u2giants/theoracle/issues/768#issuecomment-7566550829, delete the earlier revision through GitHub's web "edited" menu ("Delete revision"; there is no API for it). *Done when* the history no longer shows the name. Small; no dependencies.

**Also open, owned outside this tree (check, don't duplicate):** the answer-quality rerun in https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-09T2010Z-edge-dev4-claude-768-answer-quality-fail.md (owned by the product-journey session; retire the handoff when its two-round rerun passes); retrieval drops sources (https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-09T2239Z-edge-dev4-claude-retrieval-drops-sources.md); ClickUp content follow-up (Antigravity, https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-09T1632Z-edge-dev-antigravity-clickup-content-followup.md). If one of these has no live owner, offer to start it.

Tasks 1, 2, 6 and 9 can start now; 1 and 6 both need the release slot, so they take turns on #768.

## Child handoffs (authoritative details — do not edit)

- Brain crashes: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T0538Z-edge-dev4-claude-768-brain-crashes.md
- Collection cadence: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T0251Z-edge-dev4-claude-768-collection-cadence.md
- Test questions: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T0655Z-edge-dev4-claude-768-test-questions-ready-to-submit.md
- Eval recall + Haiku batch: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T0650Z-edge-dev4-claude-768-eval-recall-and-haiku-batch.md
- Licensing sync: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-09T2241Z-edge-dev4-claude-768-licensing-sync-scheduling.md
- Answer quality: https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-09T2010Z-edge-dev4-claude-768-answer-quality-fail.md

## Tree closed

| Session | Final state | Branch |
|---|---|---|
| 768 collection check | closed; gap proof PASS | merged + deleted |
| 993 thread relations | closed; #993 closed | merged |
| 768 submit test questions | closed; time-gated (task 4) | no commits; handoff merged |
| 768 stuck jobs (child of the one above) | closed | #1174 … #1227 merged, branches deleted |
| 768 intake cap | closed; proven | merged + deleted |
| 768 eval follow-ups (+ authority-rules child) | closed | merged; worktrees clean |
| 768 answer quality | closed; rerun with product-journey | no commits |

## 7. Constraints and gotchas

- One release at a time, claimed on #768. Never deploy without a claim.
- Verify every child's claim against GitHub and the health URL yourself.
- Quality-before-price rule for any model change (blind test).
- Never put test-question drafts, email text, or staff names on GitHub (this is a public repo).
- Show all times in EST. Git Bash `TZ=America/New_York date` prints GMT on this machine; subtract 5 hours.
- Any child idle 30 minutes: nudge, then re-route.

## 8. Access and environment

- `gh` is authenticated as u2giants on edge-dev4. Supabase MCP (supabase-oracle) handles reads. Coolify is reached through its API, per the repo's AGENTS.md.
- Secrets are in 1Password vault `vibe_coding` (the brain key: "claude anthropic Oracle API Key haiku-only"); never print values.

## 9. Open questions and risks

- The crash cause is unproven (2026-12-10). Until it's fixed, a crash can strand jobs; the orphan sweep (#1225) now recovers them within about 3 minutes.
- Under-2% unread may take more than a day at 8 workers; task 3 is the lever.
- The Haiku-only key blocks image reading until Albert rules (§0 item 1).
