---
summary: "Owner rule: use SubQ Savant as much as possible until Sunday 2026-12-13 (free week) and log detailed feedback on where it falls short; includes how to call it and the running feedback log."
kind: guide
status: active
read-when: any session in this repo needs an LLM for analysis, review, evals, drafting or a stage test before Monday 2026-12-14; or anyone compiles SubQ feedback
---

# SubQ Savant free week (until Sunday 2026-12-13, 11:59 PM EST)

Owner rule (Albert, 2026-12-07 11:00 PM EST): "Subq savant is free until the coming Sunday. Make rule for all sessions running in this repo to use it as much as you possibly can until Sunday. All they ask is that you give detailed feedback as to where it fell short for us and how they can improve it."

## The rule

1. Until Sunday 2026-12-13 11:59 PM EST, every session in this repo uses SubQ Savant (`subq-savant-1.4`) first for any model work it does: second opinions and reviews, analysis and drafting, eval and bake-off runs, and trial runs of Oracle stage prompts on real inputs. Quality comes first (owner rule, Albert, 2026-12-08 3:21 PM EST: "Don't use anything just because it's cheaper, if it's not of at least the same or higher quality output. not now, and not after Sunday."): use Savant only for work where its output is at least as good as the model you would otherwise use. Where it is known to be weaker (entity matching, process maps, anything where invented facts would do harm), use the better model and log the shortfall.
2. Every time Savant falls short, append an entry to the feedback log below in the same PR as your work (or a small docs PR). "Worked fine" entries are useful too, briefly.
3. Production stage seats (owner rule, Albert, 2026-12-08 7:40 AM EST: "don't keep subq savant just because its free. only keep it if it truly outperforms"): a production seat stays on or moves to Savant only when a blind A/B on real inputs shows it clearly beats the incumbent, with no more invented facts. Being free is never the reason. "No quality loss" is not enough. Record each result in `subq-2026-12.md`. Flat was rechecked on 2026-12-08 and reverted to `z-ai/glm-5.3-flash`: a tie on quality, and about 20x slower. No production seat uses Savant now. Revert any seat that errors in production at once. Free use for session work (rule 1) is unchanged.
4. Concurrency: SubQ allows 10 Savant calls at once for the whole company. Production no longer uses Savant (2026-12-08), so sessions share all 10: run at most 2 calls at a time per session and expect waits (`ask.py` retries for about 10 minutes on HTTP 429).
5. From Monday 2026-12-14 this rule expires, and Savant use stops unless Albert says otherwise.

## How to call it

- Key: 1Password `vibe_coding` item `subq api key for subq.ai SubQ Snap and SubQ Savant`, field `credential` (use its item id in `op://` references; the title has characters `op` rejects). Never pass it as an argument.
- One prompt: [`subq/ask.py`](subq/ask.py) (`--json` for JSON replies; latency and usage print to stderr).
- In brain code or stage trials: model id `subq/subq-savant-1.4` routes through `brain/llm.py` with `BRAIN_SUBQ_API_KEY`.
- Known API quirks: `temperature`/`top_p` other than 1 are rejected (HTTP 400); no `Retry-After` header on 429; `reasoning_effort` low|medium|high, but even `low` often spends 8000+ tokens on hidden reasoning, so give `max_tokens` of 16000 or more and treat empty content as "retry with more tokens".

## Feedback log entry format

`- YYYY-MM-DD h:mm AM/PM EST — <session/task> — <what we asked> — <where it fell short, concrete, with numbers or a short example> — <what would fix it for us> — severity: blocker | major | minor | fine`

## Feedback log

Sent to SubQ by Albert himself (2026-12-08 11:57 AM EST: "i sent it already"; reconfirmed 2026-12-09: "already sent"). Sessions do not send it again. The 4:05 AM EST 2026-12-08 entry was added to this log on 2026-12-09 from private notes.

- 2026-12-02 — bake-off round 2 — 100 real batch-stage prompts at 12 concurrent — 66/100 failed: 429 concurrency limit, then 240 s timeouts; serial retries took 1–6 min each — raise per-org concurrency well above 10 and keep latency flat under load — severity: blocker.
- 2026-12-07 9:45 PM EST — bake-off rerun — 30 simultaneous small calls — still exactly 10 accepted, 20 got HTTP 429, and 429 responses carry no `Retry-After` or rate-limit headers, so clients must guess backoff — raise concurrency for batch customers; send `Retry-After` and `x-ratelimit-*` headers — severity: blocker.
- 2026-12-07 10:30 PM EST — bake-off rerun quality (89 blind pairs vs gpt-6-luna / glm-5.3-flash) — overall parity (7.0 vs 7.1 /10) but 26 invented facts vs 6; worst in community reports (13 vs 1) and process maps (8 vs 1): claims not supported by the supplied context — stronger grounding to the provided context when the prompt says to use only it — severity: major.
- 2026-12-07 10:30 PM EST — bake-off rerun latency — median per-call seconds vs incumbent: flat 99 vs 3, relations 75 vs 16, relations_messages 56 vs 24, process 28 vs 12, reports 26 vs 11, resolve 5 vs 2 — long entity-extraction outputs are 10–30× slower; faster decode for long JSON outputs — severity: major.
- 2026-12-07 10:30 PM EST — bake-off rerun — resolve (pick the right entity among candidates) lost 1–6 to gpt-6-luna (7.3 vs 8.5) — better candidate disambiguation — severity: minor.
- 2026-12-07 10:28 PM EST — production flat switch — every call failed HTTP 400 "'temperature' must be 1" because our pipeline sends temperature 0 for deterministic extraction (208 passages failed before we reverted) — accept temperature 0 (or ignore it with a warning) like other OpenAI-compatible APIs — severity: major.
- 2026-12-07 10:55 PM EST — production flat on Savant — works: 17 extractions in the first 2 minutes, 0 errors, first call 61 s; it beat glm-5.3-flash on flat quality in the bake-off (6.6 vs 5.7) — severity: fine.
- 2026-12-07 — Snap 1.2 thread gate — answers in ~0.1 s, but its category matched our production gate verdict on only 5/10 threads (it marked 4 of 6 kept knowledge threads as droppable) — better calibration for business-knowledge vs routine threads — severity: minor.
- 2026-12-07 11:01 PM EST — free-week setup — a one-line session prompt could not get a slot for 2.5 min while production extraction held all 10; 10 concurrent calls per company is too few to share between a batch pipeline and interactive use — per-key or much higher org concurrency, or a queue instead of an immediate 429 — severity: blocker.
- 2026-12-07 11:29 PM EST — production flat on Savant, first 40 minutes — 122 passages extracted, 2 failed: one reply was not valid JSON even with `response_format: json_object` and our one repair re-ask; one passage waited over 10 minutes for a free concurrency slot and gave up — guarantee valid JSON in JSON mode; more concurrency — severity: minor.
- 2026-12-07 11:20 PM EST — 768-tests session — one 59 KB prompt (check 18 draft eval questions against the process-chart reading and ClickUp counts, JSON reply, effort medium) — never started: HTTP 429 'Concurrent requests limit exceeded' on every retry for 9 min 08 s, then gave up; production flat held the slots — a session-reserved slot or a queue with wait time instead of immediate 429 — severity: blocker.
- 2026-12-08 4:05 AM EST — 768-tests session — check 5 draft eval questions against 60 email/Teams excerpts (44 KB prompt, JSON, effort medium) — worked: slot on first try, 100 s, valid JSON, citations mostly accurate; 3 proposed points could not be verified in the cited excerpts and were dropped by hand — keep tightening grounding to supplied text — severity: fine.
- 2026-12-08 8:11 AM EST — flat head-to-head on 40 fresh production passages — at `reasoning_effort: low` and `max_tokens: 8000`, 26/40 replies came back with empty content: all 8000 tokens went to hidden reasoning (`reasoning_tokens: 8000`) on a ~1,300-token prompt that glm-5.3-flash answers in ~6 s; median Savant latency 60 s vs 6 s — make `low` effort actually cap reasoning (or reserve part of `max_tokens` for the answer), and return a clear finish reason instead of empty content — severity: blocker.
- 2026-12-10 1:44 PM EST — #768 workflow diagram bake-off — Savant 1.4 high read 36 generated diagrams at two concurrent requests — 5 timed out after retry, arrow recall was 66.9%, and 20 arrows were reversed. Median/95th-percentile latency was 69.4/292.0 s versus 8.4/11.4 s for Haiku 5.5 medium — return complete output within deadline and trace arrowheads through crossings before assigning source and target — severity: major.
- 2026-12-10 — #768 whole-document bake-off — Savant 1.4 low received one complete annotated Oracle workflow as a page image and returned no content after three 100-second request timeouts — return complete transcription and diagram structure within the request deadline, or return an explicit unsupported-image error promptly — severity: blocker.
