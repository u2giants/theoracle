---
summary: "Recommend queue starvation, duplicate collapse, and level-1/2 report lookup fixes shipped in #1298 (57406938); post-credit-refill recommendation generation remains open on #1297."
kind: handoff
issue: 1297
status: OPEN
owner: antigravity/ff50ddb6
read-when: "Verifying post-refill recommendation generation or closing issue #1297."
---

# #1297 — Recommendation refresh queue fix shipped; live generation blocked on OpenAI credits

## 0. Business decisions only the owner can make

**Blocking (external billing, outside this session):**
- Refill direct OpenAI API credits (`openai/gpt-6-luna` seat returned `HTTP 429: You have no credits remaining`). Never switch `recommend` to a lower-quality model for cost without a blind test per [AGENTS.md](https://github.com/u2giants/theoracle/blob/main/AGENTS.md).

**Already settled — do NOT re-ask:**
- `recommend` priority, duplicate collapse, and fallback to the newest level-1/level-2 reports were authorized and shipped in [#1298](https://github.com/u2giants/theoracle/pull/1298).

## 1. What this application is

[The Oracle](https://github.com/u2giants/theoracle) is POP Creations' internal company brain. It ingests email, Teams, ClickUp, meetings, and documents into Supabase Postgres (`cmap` schema), builds graph community reports (`communities`), and generates management recommendation cards (`recommend`) served by the Python brain service on Coolify (`oracle-brain`, `uge6pfm4qapktivto4981mtg`) and the Next.js web app on Vercel.

## 2. What we set out to do this session, and why

- **Goal:** Unblock stuck `recommend` refreshes queued behind the `main`-lane `decisions` backlog, prevent duplicate empty-payload refreshes from piling up, release through the [#768](https://github.com/u2giants/theoracle/issues/768) slot, and prove one `recommend` job completes reading the 2:36 PM EST+ reports.
- **Trigger:** Three empty-payload `recommend` jobs (`e40002f2` 2:36 PM EST, `8e1bc6fa` 3:47 PM EST, `f340ee2f` 5:04 PM EST) sat `queued` with 0 attempts behind ~1,993 queued `decisions` jobs on 2026-12-10.
- **Tracking issue:** [#1297](https://github.com/u2giants/theoracle/issues/1297) (linked to [#768](https://github.com/u2giants/theoracle/issues/768)).

## 3. Current state — what is true right now

- **Shipped and live on production (`57406938a2ba0f595b09996407c5e6d96643ffad`):**
  - PR [#1298](https://github.com/u2giants/theoracle/pull/1298) merged into `main` at [57406938](https://github.com/u2giants/theoracle/commit/57406938a2ba0f595b09996407c5e6d96643ffad) and passed all Brain CI + web checks.
  - Released via [#768](https://github.com/u2giants/theoracle/issues/768#issuecomment-7604839756) at 7:04 PM EST 2026-12-10; `/health` returned `{"ok":true,"db":true,"graph":true}`, `/worker/drain` confirmed `draining: false`.
- **Live queue & deduplication proof ([#1297 comment](https://github.com/u2giants/theoracle/issues/1297#issuecomment-7604891198)):**
  - `e40002f2` (`recommend`) claimed immediately at 7:04:42.900 PM EST ahead of >2,000 queued `decisions` jobs.
  - Collapsed the 2 redundant queued `{}` jobs (`8e1bc6fa`, `f340ee2f`; log: `collapsed 2 duplicate queued recommend job(s)`).
  - Read `graph_version = 106` reports (`13` level-1, `1` level-2) despite `graph_version = 107` having `level = 0` only, extracting `candidates: 11`.
  - `e40002f2` finished `done` at 7:06:06.424 PM EST; `cmap.job` has `0` queued, `0` running, `0` failed `recommend` rows.
- **Still open (`- [ ] live proof` on [#1297](https://github.com/u2giants/theoracle/issues/1297)):**
  - All `11` candidates returned `failed: 11, recommendations: 0` (`frontier_calls: 51`) because `recommend` is seated on `openai/gpt-6-luna` and direct OpenAI API returned `HTTP 429: You have no credits remaining`. `cmap.recommendation` still has `143` rows (newest `2026-12-04 20:13:15 EST`).

## 4. Everything we tried that did NOT work

- **Relying on `current_graph_version(conn)` in `_candidates`:** `communities` continuation `27eae9ec` crashed at 5:37 PM EST with OpenAI 429 after writing `level = 0` rows at `graph_version = 107` and before writing `level = 1` or `level = 2`. `MAX(graph_version)` returned `107`, which held zero level-1/2 reports. Fixed `_candidates` in [recommend.py](https://github.com/u2giants/theoracle/blob/57406938a2ba0f595b09996407c5e6d96643ffad/apps/brain/brain/recommend/recommend.py#L210-L246) to match `answer._load_reports`.
- **Removing `enqueue_job` from `communities.py` without updating offline mock tests:** Initial CI failed 5 parameterized tests in [test_community_budget.py](https://github.com/u2giants/theoracle/blob/57406938a2ba0f595b09996407c5e6d96643ffad/apps/brain/tests/test_community_budget.py#L31) that monkeypatched `communities.enqueue_job`; updated them to patch `_enqueue_recommend`.

## 5. Root causes and key findings

1. **Starvation:** `recommend` was missing from `PRIORITY_KINDS` in [worker.py](https://github.com/u2giants/theoracle/blob/57406938a2ba0f595b09996407c5e6d96643ffad/apps/brain/brain/worker.py#L183-L209), so `main`-lane FIFO ordering put it behind ~1,993 `decisions` jobs.
2. **Duplicate pile-up:** `handle_communities` in [communities.py](https://github.com/u2giants/theoracle/blob/57406938a2ba0f595b09996407c5e6d96643ffad/apps/brain/brain/graph/communities.py#L3031-L3068) called unconditional `enqueue_job("recommend", {})` on every pass; replaced with advisory-locked `_enqueue_recommend()` (`WHERE NOT EXISTS` queued `{}` row) plus `_collapse_queued_duplicates()` in [recommend.py](https://github.com/u2giants/theoracle/blob/57406938a2ba0f595b09996407c5e6d96643ffad/apps/brain/brain/recommend/recommend.py#L427-L450).
3. **Partial build masking:** `recommend._candidates` now reads each active eligible function's newest level-1 report and the newest level-2 report, and verifies live workspace-eligible sources (`LIVE_SOURCE_SQL` and `map_eligible`) before sending findings to the model.

## 6. Exact next steps

1. Confirm direct OpenAI API credits have been refilled (check container logs for absence of `HTTP 429: You have no credits remaining` on `openai-direct/gpt-6-luna`).
   You'll know it worked when `communities` or `relations` calls succeed without 429 credit errors.
2. Ensure a post-refill `recommend` job runs (either queued naturally by the next `communities` completion or queued once with `{}` payload if none ran after refill).
   You'll know it worked when `cmap.job` shows a post-refill `recommend` row in `state = 'done'` with `"failed": 0` in `payload->'usage'` and `0` duplicate queued `recommend` jobs piled up.
3. Post the signed, counts-only final proof comment on [#1297](https://github.com/u2giants/theoracle/issues/1297), close `#1297`, and delete this `HANDOFF.d/` file under the successor rule in [AGENTS.md](https://github.com/u2giants/theoracle/blob/main/AGENTS.md).
   You'll know it worked when `#1297` is closed with no unchecked `- [ ]` items and this handoff file is removed on `main`.

## 7. Constraints and gotchas in force

- Numbers and IDs only on GitHub (public repo); never post company text or answer/report prose. Sign every GitHub post.
- One release at a time through [#768](https://github.com/u2giants/theoracle/issues/768); always verify `draining: false`.
- Supabase session pooler cap is 15 clients (brain holds 13).
- Do not change `recommend` model seat (`openai/gpt-6-luna`) for cost without a blind quality test.

## 8. Access and environment

- Production brain: Coolify app `uge6pfm4qapktivto4981mtg` (`https://oracle-brain.designflow.app`), managed via `vps2` and 1Password vault `vibe_coding` (same references as [the round-2 handoff](https://github.com/u2giants/theoracle/blob/main/HANDOFF.d/2026-12-10T1746Z-edge-dev4-claude-768-answer-quality-round2.md)).

## 9. Open questions and risks

- Because `run_recommend` catches per-candidate exceptions and marks the job `done` (`failed: 11, recommendations: 0`), `e40002f2` is no longer `queued` or `failed`; a fresh `recommend` pass after OpenAI credit refill (via the next `communities` job or one `{}` enqueue) is required to generate recommendations from the `graph_version = 106` (or newer) reports.
- `communities` job `5ffb3927` was running on `57406938` as of 7:06 PM EST; if it hits OpenAI 429, it will also fail until credits are refilled.
