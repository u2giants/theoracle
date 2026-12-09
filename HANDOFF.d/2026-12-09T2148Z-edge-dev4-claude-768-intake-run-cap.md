---
summary: "The $5 per-run intake cap now counts sorting spend. It is merged but not live, because every brain release today stalled on long relations jobs."
kind: handoff
issue: 768
status: BLOCKED
owner: claude/768-intake-run-cap
read-when: "Releasing the brain image, or resuming #768 task 5 (the $5 per-run intake cap)."
---

# Oracle — $5 per-run intake cap (task 5 of #768)

## 0. Business decisions only the owner can make

**Blocking:**
1. **May a release restart the brain while long jobs are still running?** Every brain release on 12-09 aborted, at 3:35, 4:18 and 4:47 PM EST. In each case about 64 "relations" jobs had run 1 to 1.5 hours, far past their usual 30 minutes, and never let the drain finish. If the brain restarts anyway, those jobs restart from the beginning about 3 minutes later, and their in-progress work is redone. *Recommendation: yes, but only for jobs running more than 60 minutes, as a documented release rule.* Today's rule in [deployment.md](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md) forbids it. This is a coordinator or Albert call, so the session did not do it.

**Already settled — do NOT re-ask:**
- Albert said yes to the cap on 2026-12-09: "$5 with which service? if sorting is done by a decision model $5 should be more than enough." The coordinator read that as a yes. The cap is total AI spend across every provider for one run.
- The quality-before-price rule stands: the cap must not change which model does the work. It doesn't. It only stops the run and leaves the rest queued.

## 1. What this application is

Oracle (https://github.com/u2giants/theoracle) is POP Creations' company brain. It reads email, Teams, ClickUp and other sources, extracts facts, and answers business questions. The brain service runs on Coolify at https://oracle-brain.designflow.app (application uuid `uge6pfm4qapktivto4981mtg`). Releases go one at a time, through a slot claimed and released in comments on [#768](https://github.com/u2giants/theoracle/issues/768).

## 2. What this session set out to do

Coordinator task 5 (from [the coordinator handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-08T2232Z-edge-dev4-claude-close-nested-oracle-coordinator.md)): measure what one intake/sorting run costs, by provider, and post it on #768. Then make $5 the total cap for one run, live.

## 3. Current state

- **Costs measured and posted** at 4:21 PM EST: https://github.com/u2giants/theoracle/issues/768#issuecomment-7566233461. A normal run costs well under $5.
- **Code merged:** [PR #1162](https://github.com/u2giants/theoracle/pull/1162) (merge commit `aa59715ddc853fbfccfef8cc70502c31a233e18a`), plus the test fix [PR #1175](https://github.com/u2giants/theoracle/pull/1175). The image `ghcr.io/u2giants/theoracle-brain:aa59715ddc853fbfccfef8cc70502c31a233e18a` was built successfully. Any later main SHA also contains it.
- **NOT live.** The release at 4:28 PM EST was aborted at the drain step, with workers undrained and confirmed `draining: false` at 4:47 PM EST. The abort is posted at https://github.com/u2giants/theoracle/issues/768#issuecomment-7566890685. Production still runs the older image, where `BRAIN_INTAKE_MAX_USD=5.00` caps only the extraction estimate.
- The merged-but-unreleased fixes waiting to ship together are #1158, #1160, #1162 and #1175, plus #1151 and #1153 if they are not yet live.

## 4. What did not work

- **The release drain.** It drained at 4:28 PM EST and waited 18 minutes; running jobs went from 83 to 68. 64 `relations` jobs that had been running 68 to 87 minutes (up to 7 attempts) never finished. The database showed no lock waits, so the jobs are probably stuck in model calls or backoff. Antigravity hit the same wall at 3:35 and 4:18 PM EST.
- **Hand-written wait loops in Bash** (`gh run watch`, `timeout ... gh run watch`) are refused by this machine's permission policy. Use `ai-pr-wait`.
- **Running `op` directly in Git Bash** is not signed in. Use the 1Password MCP `op_run` with `op://vibe_coding/<item-id>/<field>` references. Item titles with spaces or parentheses fail to parse in references, so use item ids.
- **OpenAI's spend API** (`/v1/organization/costs`) returns 403 with the Oracle project key. No admin key exists, so GPT-6 Luna spend was computed from token counts × the live list price.

## 5. Findings

- **Sorting is not done by the decision model today.** The `intake_gate` seat is `openai-direct/gpt-6-luna` (set on the models page, flex tier). `liquid/d1.3-ultra` (`BRAIN_DECISION_MODEL`) is the fallback sorter and also runs passage-type, business-area and date checks. You can confirm this with `GET /models` (x-brain-token).
- **Before #1162**, the cap (`intake_spend_cap`) charged only the estimated extraction of kept threads ([ingest.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/ingest.py)). Sorting spend was never counted.
- **After #1162:**
  - [spend.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/spend.py) has `RunBudget` and `usd_per_token`. Prices come from OpenRouter's `/models/{id}/endpoints`, using the highest endpoint price, cached 10 minutes. Unlisted models get a conservative fallback.
  - `gate_pending_threads(..., budget=)` in [gate.py](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/gate.py) reserves each thread's worst-case cost and stops at the cap. The threads it doesn't reach stay `pending`.
  - Ingest gets what sorting left. Run counts now include `gate_usd`, `gate.usd`, `gate.left_at_cap` and `stopped_at_cap`.
- **Measured costs:**
  - Sorting a full 2,000 threads: at most $1.20 at Luna list price, or about $0.05 on the decision model.
  - Extraction averages about $0.55 per run.
  - Whole-account OpenRouter spend on 12-08: GLM-5.3 Flash $9.59, Voyage $2.35, Liquid $1.25.
- **The brain-tests check already fails on main**, from tests that #1162 didn't touch: citation, interview, and service start. See #1158 and #1160.

## 6. Exact next steps

1. Get the section 0 answer. If the answer is no, someone must first fix the stuck `relations` jobs, for example with a per-job time limit. That's a separate task on #768.
2. Check the release slot is free: the last #768 comment that mentions the slot must be a "Released" note. Then post "Release slot claimed".
3. Release the brain image at the current main SHA, following [deployment.md](https://github.com/u2giants/theoracle/blob/main/docs/deployment.md): drain, wait for running=0 (25-minute ceiling), pin `BRAIN_IMAGE_TAG`, deploy, check health with `draining: true`, undrain, confirm jobs resume. Use the 1Password items "Oracle Brain shared token - The Oracle (BRAIN_SHARED_TOKEN)" and "Coolify API token - Oracle deploy - release sessions only (theoracle)". The Coolify API is on the tailnet at http://100.66.37.58:8000/api/v1; the public address times out. You'll know it worked when health is ok/db and `draining: false`, with jobs running.
4. Prove the cap is live. After the next hourly `intake_ingest` run with payload `{}`, read the brain's application logs through the Coolify API (`/applications/uge6pfm4qapktivto4981mtg/logs`). Find the line `intake_ingest: {...}`. It must contain `gate_usd`, and `gate_usd` plus `estimated_usd` must be ≤ 5. Post that on #768 and delete this handoff file.

## 7. Constraints and gotchas

- One release at a time, through the #768 slot comments. Always undrain, even when a release aborts.
- Never redeploy with running jobs unless the section 0 answer allows it.
- No model-specific prices or model ids in code. Prices come from the live catalog.
- Show times in EST.

## 8. Access and environment

- Secrets are in the 1Password vault `vibe_coding`:
  - OpenRouter Management API Key (for the activity endpoint)
  - Oracle brain shared token
  - Coolify read-only observer token (cannot read env values)
  - Coolify deploy token, for release sessions
- The Supabase MCP `supabase-oracle` reads the Oracle database.
- `gh` is authenticated as u2giants.

## 9. Open questions and risks

- (12-09) The per-thread intake runs that the collector queues each get their own $5 cap. Each is tiny, but there is no daily total cap. That would be a separate decision for Albert.
- (12-09) Worst-case reservation overstates sorting spend, by about 3× for Luna. Extraction therefore gets a little less of the $5 than it could. That is acceptable because sorting is at most about $1.20 a run.
