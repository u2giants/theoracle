---
issue: 768
status: OPEN
owner: claude session "768 unstick relations" (edge-dev4), #768 pipeline follow-on
---

# #768 — Email/Teams reading: relations throughput and hung relations jobs (2026-12-10)

## 0. Business decisions only the owner can make

None. Every next step below is engineering inside existing authority. The coordinator ruled (2026-12-09) that raising worker slots is approved while the database stays idle.

## 1. What this application is

Oracle (https://github.com/u2giants/theoracle) is POP Creations' company brain. The Python brain service (`apps/brain`) runs on Coolify (`https://oracle-brain.designflow.app`, Coolify app `uge6pfm4qapktivto4981mtg`) and reads email, Teams, ClickUp and other sources into a company map in Supabase. Email/Teams threads pass through `read_source` → `classify_extract` → `relations`; a source becomes `read_state='read'` only when `relations` finishes (search-only `rag_only` threads become `read` right after `read_source`).

## 2. What we set out to do, and why

Another session waits to submit 21 eval test questions until unread email/Teams sources fall under 2% (#768). On 2026-12-09 4:34 PM EST reading had stalled at 22.7% unread. This session's job was to unstick the pipeline, then (coordinator follow-on) find the real bottleneck and raise relations workers if the database had headroom.

## 3. Current state (8:24 PM EST 2026-12-09)

Done, merged and live (brain image `2f565c31`, released 8:24 PM EST, `BRAIN_RELATIONS_WORKERS=8`):
- https://github.com/u2giants/theoracle/pull/1174 — flex relations bundles stop at 48 windows (`FLEX_BUNDLE_MAX_WINDOWS` in https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/extract/relations.py); even-numbered general readers drain `classify_extract` first (`CLASSIFY_READER_KINDS` in https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/worker.py).
- https://github.com/u2giants/theoracle/pull/1199 — `ensure_chain` is a priority kind; a healed `read_source` job is dated like its source; intake inserts each `read_source` job in the same commit as its source (https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/ingest.py). Also fixed the pre-existing failing test `test_sorting_spend_counts_against_the_same_run_cap`.

Measured (counts only, posted on #768: https://github.com/u2giants/theoracle/issues/768#issuecomment-7571637399):
- Email/Teams `read`: 21,522 (5:50 PM EST) → 21,583 (6:49 PM EST, ~60/h) → 23,596 (7:51 PM EST, ~2,000 in 30 min after #1199).
- Unread email/Teams: 3,197 of 27,401 (11.7%) at 7:51 PM EST. Jobless "queued" sources: 3,457 → 0.

Not done: unread is still far above the 2% target. Remaining sources mostly need `relations`.

## 4. What did NOT work

- Waiting for a release drain to reach running=0 while 16-job flex bundles held 465–970 chunk threads: two releases (3:15 and 3:52 PM EST) aborted after their drain ceilings. Fixed by #1174.
- The first explanation (orphans left by a 4:18 PM EST restart) was wrong: that release was aborted, no restart happened; the jobs were live.

## 5. Root causes and key findings

- `read` only rises when `relations` finishes; relations is now the limit.
- From 7:25 to 7:51 PM EST only 32 email/Teams relations jobs finished with 8 workers. 17 relations jobs started 7:24–7:41 PM EST then wrote 0 relations extraction rows for 8+ minutes (hung); the 8:17 PM EST deploy killed them and the startup sweep requeued them.
- A healthy flex bundle (30–139 chunks) finished in 4–5 minutes at 5:37–5:43 PM EST. So the hang, not the bundle size, is the current problem.
- Database had headroom throughout (3 active queries, no `DataFileRead` build-up). OpenAI calls all returned 200 in sampled logs; no credit errors.
- Production Anthropic key is a Haiku-only workspace: Sonnet vision calls get 429 "0 requests per minute" (deliberate per the answer-quality session; leave it). ClickUp xlsx reads took 20+ minutes during drains, possibly related.
- The orphan sweep runs only from the main worker loop 180 s after boot; undrain after the sweep (about 3–4 min after health ok) so it is not delayed by a long first job.
- 894 `decisions` jobs (oldest 12-05) still queue on the single main worker.

## 6. Exact next steps

1. Measure the post-release rate: query email/Teams `read` at 8:24 PM EST and again 30+ minutes later; post counts on #768.
2. If relations jobs again run 10+ minutes with no new `cmap.extraction` rows (`stage='relations'`), pull brain logs from Coolify (`GET /applications/uge6pfm4qapktivto4981mtg/logs?lines=5000`) and find where `handle_relations` blocks: flex calls in `run_flex` (https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/llm_batch.py), the sequential sync fallback `_call_with_retries` with 180 s timeouts, or a DB lock (check `pg_stat_activity` for `Lock` waits).
3. Fix the hang with the smallest change, test, PR, merge after brain tests pass, release through the #768 slot.
4. Done when unread email/Teams falls under 2% (about 550 of 27,400), then tell the test-questions session.

## 7. Constraints and gotchas

- Releases go one at a time through a signed "Release slot claimed" / "Released" comment on #768; check `GET /worker/drain` first. Another session deployed mid-slot on 2026-12-09 7:21 PM EST and my next deploy rolled its change back; always deploy current main tip and check ancestry (`git merge-base --is-ancestor`).
- Normal drain-to-zero applies; deploying over in-flight jobs is acceptable only when they are hung (no progress) or by coordinator ruling, and must be stated with counts.
- Never put email text on GitHub. Times in EST from the system clock.

## 8. Access and environment

- Coolify token: 1Password `vibe_coding` item `u3aqw63jqnkmnziip3gp5hwb5m`; API base `https://coolify.designflow.app/api/v1`.
- Brain token: 1Password `vibe_coding` item `4lm6bpl7bc25lqne4meumwcd2a`, field `BRAIN_SHARED_TOKEN`, header `x-brain-token`.
- Database: Supabase MCP (read-only SQL on `cmap.job`, `cmap.source`, `cmap.extraction`).

## 9. Open questions and risks

- Why relations jobs hang with 8 workers (OpenAI flex concurrency 8 per worker = 64 concurrent calls; possible flex throttling that is retried silently).
- Whether `decisions` should leave the single main worker.
