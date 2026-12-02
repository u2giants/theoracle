---
summary: "2026-12-01 owner ruling: route openai/* via direct OpenAI key (PR #772), consolidate triage on OpenRouter liquid/d1.3-ultra (PR #774), and retire scaledown.ai."
kind: decision
status: current
read-when: configuring Brain decision/routing models, touching OpenRouter Decisions vs chat seats, or auditing why scaledown.ai was removed
---

# Decision — Consolidate Decisions on `liquid/d1.3-ultra`, Route `openai/*` Direct, and Retire `scaledown.ai`

**Date:** `2026-12-01` (verified live in production `8:10 PM EST`)  
**Tracking:** [u2giants/theoracle#768](https://github.com/u2giants/theoracle/issues/768), [PR #772](https://github.com/u2giants/theoracle/pull/772) (`0b881a56`), [PR #774](https://github.com/u2giants/theoracle/pull/774) (`41712719`)

## Rulings & Architecture

1. **Direct OpenAI routing for `openai/*` (`PR #772`):** When `OPENAI_API_KEY` or `BRAIN_OPENAI_API_KEY` is configured, all `openai/*` chat completions (`gpt-6-luna`, etc.) route directly to `https://api.openai.com/v1` via [`apps/brain/brain/llm.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/llm.py) rather than OpenRouter, translating OpenRouter `reasoning` objects into OpenAI `reasoning_effort` and `max_tokens` into `max_completion_tokens`.
2. **Consolidate high-volume triage on OpenRouter Decisions (`BRAIN_DECISION_MODEL`, `PR #774`):** Configured as `liquid/d1.3-ultra` via [`apps/brain/brain/decisions.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/decisions.py) (`https://openrouter.ai/api/alpha/decisions`) across:
   - Flat chunk classification ([`extract/flat.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/extract/flat.py)) before `flat`-seat entity extraction.
   - 13-function assignment ([`function_assign.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/function_assign.py)).
   - Messy-stream intake gating ([`intake/gate.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/intake/gate.py): 1 `choice` + 4 `noul` safety flags).
   - Teams interview reply/intent/profile checks ([`interview/inbound.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/interview/inbound.py), [`interview/profile.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/interview/profile.py)).
   - Source printed-date `noul` pre-screen ([`read/dates.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/read/dates.py), threshold `0.35`) before `flat`-seat date extraction (`liquid/d1.3-ultra` only serves `/api/alpha/decisions`, not text extraction).
3. **Retire `scaledown.ai` completely (`PR #774`):** Live 189-call benchmarking on frozen Oracle data favored `liquid/d1.3-ultra` on accuracy, latency (`175–269 ms` p50 vs `409–17,615 ms`), reliability (`0` errors vs `ReadTimeout`/`429`/`504`), and cost. Removed all ScaleDown code and env vars: [`answer.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/answer/answer.py) `_compress_passages()` passes retrieved passages verbatim, [`meetings/sweep.py`](https://github.com/u2giants/theoracle/blob/main/apps/brain/brain/meetings/sweep.py) `summarize()` uses the `flat` seat, and `Settings` ignores removed Coolify env keys.
4. **Do NOT route high-precision extraction/grounding onto decision models:** `contradictions`, blind entity merging (`resolve.py` -> direct `gpt-6-luna`), and answer `H1` grounding (`claude-haiku-5.5`) failed the accuracy bar on decision models and remain on generative seats.
