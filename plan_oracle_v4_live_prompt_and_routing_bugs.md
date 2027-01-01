---
summary: "Executable implementation plan to fix the five live Oracle v4 prompt, output-budget, and endpoint-routing bugs uncovered by the 2027-01-01 swarm bake-off."
kind: plan
status: open
read-when: "fixing the five live prompt, thinking-truncation, schema, and decision-routing bugs in ops_answer, ops_extract, ops_blind_verify, ops_embed, and interview_clarify; read STATUS first"
---

# Implementation Plan — Fix Five Live Oracle v4 Prompt & Routing Bugs

Written 2027-01-01 (EST) for Albert Hazan, anchored on `u2giants/theoracle` `main` at `84e7f233`.
Companion handoff: [`HANDOFF.d/2027-01-01T2120Z-edge-dev-antigravity-oracle-v4-prompt-routing-bugs-plan.md`](HANDOFF.d/2027-01-01T2120Z-edge-dev-antigravity-oracle-v4-prompt-routing-bugs-plan.md).
Evidence source: [`evals/bakeoffs/2027-01-01-oracle-v4-caching-and-session-persistence.md`](evals/bakeoffs/2027-01-01-oracle-v4-caching-and-session-persistence.md) (PR `#3431`, Dropbox archive `Dropbox/ai/bake-offs/theoracle/2027-01-01-oracle-v4-caching-and-session-persistence-swarm.zip`, SHA-256 `d675259f45e6b50f`).

---

## STATUS — read this first

**Fresh session starts at:** Step 1 below (after reading this STATUS table and the companion handoff). No implementation commits from this plan have landed yet; PR `#3422` (`f456e058`) and PR `#3426` (`a9318ad9`) already fixed parts of Bug 2 and Bug 4 on `main`, and Steps 4 and 5 close their remaining gaps and live verification.

| Step | Bug(s) | Title | Role | State | Evidence / blocker | Updated (EST) |
|---|---|---|---|---|---|---|
| 1 | Bug 1, Bug 5 | Add provider-safe Anthropic thinking-disabled native Messages route (`llm.py`, `anthropic_batch.py`, `stage_chat.py`) | `lead-only` | ⬜ open | — | 2027-01-01 |
| 2 | Bug 1 | Fix `ops_answer` 192-token thinking truncation, distinguish truncated vs truthful `[]`, and route Decision-model fallback cleanly (`main.py`) | `lead-only` | ⬜ open | Depends on Step 1 | 2027-01-01 |
| 3 | Bug 3 | Fix `ops_blind_verify` Decision-model chat-endpoint 400 and explicit `BlindDecision` schema/enum contract (`__main__.py`, `obligation_blind_verify.md`) | `lead-only` | ⬜ open | Depends on Step 1 | 2027-01-01 |
| 4 | Bug 2 | Align `observation_read.md` zero-based clause index & `ObservationKind` enum contract with `ReadInput` and `prompt_hash` | `helper-ok` | ⬜ open | Partial schema injection already on `main` (`f456e058`) | 2027-01-01 |
| 5 | Bug 4 | Add `ops_embed` query-vector regression test + same-space fallback guard (no cross-model vector mixing) (`main.py`, `test_ops_answer_live_wiring.py`) | `helper-ok` | ⬜ open | Core `input_type="query"` already on `main` (`a9318ad9`) | 2027-01-01 |
| 6 | Bug 5 | Fix `interview_clarify` 300-token thinking truncation + POP standard-term guard (`converse.py`, `interview_clarify.md`) | `helper-ok` | ⬜ open | Depends on Step 1 | 2027-01-01 |
| 7 | All 5 | Run full pytest/mypy gates, open PR, merge, verify Coolify deploy SHA parity, and run manual live proof across all 5 fixes | `lead-only` | ⬜ open | Depends on Steps 1–6 | 2027-01-01 |

---

## Part 1 — Why

### 1. The ultimate goal — what we are actually trying to achieve

Every live AI call inside The Oracle must actually reach the right provider endpoint and return a valid, complete, schema-compliant answer instead of silently truncating inside hidden reasoning tokens, crashing with HTTP 400 on the wrong API surface, or failing JSON validation and falling back to unselected rows or verbatim restatements.

When this plan is done:
- Asking Oracle a question on `/map` (`ops_answer`) stops silently dropping 33–42% of Haiku selections due to hidden thinking tokens filling the 192-token cap, halves answer-selection latency, and never crashes if POP Admin's `liquid/d1.3-ultra` fallback takes over.
- Overdue obligation checks (`ops_blind_verify`) actually run cleanly on POP Admin's configured Decision-model primary (`liquid/d1.3-ultra`) AND its Haiku fallback with zero schema parse failures while still preserving exact `supporting_span_ids` proof required before closing any obligation.
- Observation reading (`ops_extract`) carries an unambiguous, hash-tracked zero-based clause and enum contract directly in `observation_read.md` so prompts, stored `prompt_hash` provenance, and offline evals all agree.
- Search query embeddings (`ops_embed`) are regression-tested end-to-end with `input_type="query"` and protected against accidental cross-model vector-space mixing.
- The Teams interview clarification step (`interview_clarify`) stops returning empty replies 100% of the time at its 300-token cap and enforces POP standard approval wording when reactivated on `#604`.

**If a step conflicts with this goal, the goal wins — stop and flag it.**

### 2. What this application is

The Oracle (`https://oracle.designflow.app`) is POP Creations / Spruce Line's internal operational Company Brain (Oracle v4).
- **Repository:** `u2giants/theoracle` (single long-lived branch `main`, PR-only merge).
- **Stack & runtime:**
  - `apps/web`: Next.js 16 (TypeScript, React 19) deployed on Vercel (`prj_rP6Jlima7iK1paffEPhLqxlswGsC`).
  - `apps/brain`: Python 3.12 FastAPI API (`oracle-api`) + background worker (`oracle-worker`), built as `ghcr.io/u2giants/theoracle-brain` and deployed on Coolify (`hetz`, Ashburn, VA).
  - Database: Dedicated 16 GB Hetzner Ashburn Postgres 18.7 (`ops` and retained `cmap` schemas).
  - Model/endpoint configuration: POP Admin (`core.get_app_ai_runtime_config('oracle')` via `SHARED_AI_DATABASE_URL`), read dynamically at runtime by `apps/brain/brain/seats.py` and `apps/brain/brain/main.py` — **never hardcoded in Oracle code** (owner ruling 2026-12-11, `#1363`).

### 3. What triggered this work

On 2027-01-01, an 8-subagent Codex (`gpt-6.2-sol`, `medium`) live bake-off swarm audited every AI call site in Oracle (`evals/bakeoffs/2027-01-01-oracle-v4-caching-and-session-persistence.md`, merged in PR `#3431`) and uncovered five live prompt, token-budget, and routing failures:
1. **`ops_answer` (Bug 1):** Live production wire (`max_tokens=192`, Haiku adaptive thinking left on) produced **30/90 (33%) invalid/truncated selections** single-turn (`Mean F1 0.661`, p50 `1.14s`) and **25/60 (42%)** multi-turn (`54/55` length-limited). Disabling thinking dropped errors to **2/90**, lifted Mean F1 to **0.812**, and halved p50 latency to **0.51s**. In addition, POP Admin assigns `liquid/d1.3-ultra` as `ops_answer` fallback, which `main.py` currently routes to chat completions (HTTP 400).
2. **`ops_extract` (Bug 2):** `observation_read.md` asked for *"numbered clauses"* without defining zero-based `clause_index` or the six `ObservationKind` enum literals, producing **256 validation errors and 0 valid nonempty replies across 540 attempts**. Adding the explicit schema dropped errors to **0/45** and lifted recall **0% → 50%**. Parallel PR `#3422` (`f456e058`) patched `brain/__main__.py:_read_item()` to append `json_schema()`, leaving `observation_read.md` itself (and `extract_observations.py`'s `prompt_hash`) out of sync with the runtime prompt.
3. **`ops_blind_verify` (Bug 3):** `brain/__main__.py:_check_overdue()` sends POP Admin's primary `liquid/d1.3-ultra` to OpenRouter Chat Completions -> **HTTP 400** (reproduced live). When falling back to Haiku 5.5, `_check_overdue` sends only `"Return a JSON object with verdict and supporting_span_ids."` without permitted verdict enum strings, producing **67/208 (32%) parse errors** (`64.9%` accuracy). Adding the explicit verdict contract dropped Haiku errors to **0/208** and lifted accuracy to **94.2%** (`0` false closures); routing `liquid/d1.3-ultra` to `/api/alpha/decisions` scored **202/208 (97.1%, 0 false closures)**.
4. **`ops_embed` (Bug 4):** Live Perplexity models (`perplexity/pplx-embed-v2-context-9b` & `0.6b`) returned **HTTP 400** when `input_type="query"` was omitted. Parallel PR `#3426` (`a9318ad9`) landed the `input_type` fix in `embed.py` and `main.py`, leaving unit regression coverage on `main.py:embedding()` and documentation/guarding of the unused fallback slot (`model, _ = configured`) to close cleanly.
5. **`interview_clarify` (Bug 5):** `brain/interview/converse.py:_clarified()` calls Haiku 5.5 with `max_tokens=300` and default adaptive thinking enabled -> **6/6 native and 6/6 chat-compat probes returned empty/length-limited replies**, silently degrading every unclear employee reply to verbatim restate. Disabling thinking recovered valid JSON on **6/6**, though recovered replies occasionally used non-standard wording (`"sign-off"`), requiring a POP standard-terms guard.

### 4. Scope — in and out

**In scope:**
- Shared Anthropic thinking-disabled transport support in `apps/brain/brain/llm.py`, `apps/brain/brain/anthropic_batch.py`, and `apps/brain/brain/stage_chat.py` (cleanly stripped for all non-Anthropic providers).
- Fixing all remaining live code, prompt, and test gaps across the five bugs (`ops_answer`, `ops_extract`, `ops_blind_verify`, `ops_embed`, `interview_clarify`) on `u2giants/theoracle` `main`.
- Unit, adversarial, and live verification proving each fix works end-to-end after Coolify deploy.

**Explicitly NOT in this plan (out of scope):**
- Implementing prompt/context caching (`cache_control`) or Ask Oracle multi-turn session persistence (separate follow-up plan AFTER these 5 baseline bugs are fixed and verified, so we never cache broken outputs).
- Turning on the Teams interview bot (`BRAIN_INTERVIEW_ENABLED` stays `false`; reactivation remains gated on `#604`).
- Changing POP Admin UI (`u2giants/central_admin`), POP Admin database tables (`popcre/shared-db`), `dflow_prod`, `coldlion`, or `apps/web` UI screens.
- Hardcoding any vendor model ID or fallback model name in Oracle code (`assert_zero_hardcoded_models` must remain green).
- Any `ops` or `cmap` SQL schema migration (zero DB migrations needed).

---

## Part 2 — What we already know

### 5. Current state of the code (verified on `origin/main` at `84e7f233`)

- **`apps/brain/brain/llm.py:1866-1940`:** `_post_chat_to()` already supports an internal `_anthropic_effort` key: when set on `ANTHROPIC_BASE_URL`, it switches `request_url` to `anthropic_batch.MESSAGES_URL` (`https://api.anthropic.com/v1/messages`), sets `x-api-key` + `anthropic-version`, translates the body via `anthropic_batch._native_request(body)`, and normalizes the reply via `anthropic_batch._as_chat_completion(data, batch=False)`. **Gap:** `_anthropic_effort` currently raises `error_cls` if sent to a non-Anthropic route (lines `1876-1877`) and only enables adaptive thinking — there is no way to request `thinking: {"type": "disabled"}` that safely degrades to a no-op on non-Anthropic providers (such as OpenRouter, Meta, OpenAI, or Straitly).
- **`apps/brain/brain/anthropic_batch.py:121-175`:** `_native_request()` validates keys against a strict allowlist (`model`, `messages`, `max_tokens`, `max_completion_tokens`, `response_format`, `stop`, `stream`, `reasoning_effort`) and when `reasoning_effort` is truthy sets `params["thinking"] = {"type": "adaptive"}` and `params["output_config"]["effort"] = effort`. **Gap:** Cannot emit `params["thinking"] = {"type": "disabled"}` (and omits `output_config.effort` when thinking is disabled).
- **`apps/brain/brain/stage_chat.py:113-135`:** `ops_chat()` calls `llm.post_chat_with_rescue({"model": model, "max_tokens": max_tokens, "messages": messages}, ...)` with no parameter to disable hidden thinking.
- **`apps/brain/brain/main.py:114-131` (Bug 4 — core fixed, test/guard pending):** `embedding()` now calls `embed._embeddings_payload(texts, settings, model, input_type="query")`. `apps/brain/brain/embed.py:216-233` now adds `"input_type": "query"` (or `"document"`) for `perplexity/` and `"search_query"`/`"search_document"` for `cohere/`. `main.py:119` still unpacks `model, _ = configured` without documenting/enforcing why cross-model fallback is intentionally disabled.
- **`apps/brain/brain/main.py:165-225` (Bug 1 — UNFIXED):** `selector("ops_answer")` calls `stage_chat.ops_chat(..., max_tokens=192)` with no thinking-off flag, silently treats malformed/truncated replies the same as empty/fallback (`return Selection(fallback.indices, cost)` at line `205` — which on an abstention question returns the first 12 irrelevant passages as if they answered the question!), and routes non-reranker backups (such as `liquid/d1.3-ultra`) to `ops_chat` (HTTP 400).
- **`apps/brain/brain/__main__.py:513-527` & `apps/brain/ops/prompts/observation_read.md:1-37` (Bug 2 — PARTIALLY FIXED):** PR `#3422` (`f456e058`) added `observation_list.json_schema()` inside `__main__.py:_read_item()` and `{"observations": [...]}` unwrapping in `_ask_ops()` (lines `97-109`). However, `apps/brain/ops/prompts/observation_read.md:9` still says *"Read the numbered clauses"* (contradicting 0-based `ReadInput.clauses`), does not state the 6 `ObservationKind` enum literals, and `apps/brain/ops/extract_observations.py:345` computes `prompt_hash` solely over `observation_read.md` — so the schema change in `__main__.py` is invisible to `prompt_hash` provenance!
- **`apps/brain/brain/__main__.py:580-632` & `apps/brain/ops/prompts/obligation_blind_verify.md:1-16` (Bug 3 — UNFIXED):** `_check_overdue()` calls `_ask_ops(settings, seat, model, backup, prompt + "\nReturn a JSON object with verdict and supporting_span_ids.", asdict(data), TypeAdapter(BlindDecision), before_send)`. It NEVER checks `decisions.is_decision_model(model, settings)` (unlike `_triage_window` at line `277` of the same file!) and NEVER passes `TypeAdapter(BlindDecision).json_schema()` or the permitted verdict strings (`still_waiting`, `answered`, `superseded`, `unclear`). Note also `apps/brain/ops/fold_obligations.py:451-458` (`_supported_closure`): any `answered` or `superseded` verdict MUST include non-empty `supporting_span_ids` pointing to later spans in `evidence.spans` (excluding `opening_span_id`) or `verify_before_alert` rejects the closure as `"blind_read_unclear"`.
- **`apps/brain/brain/interview/converse.py:160-185, 520-565` & `apps/brain/brain/prompts/interview_clarify.md` (Bug 5 — UNFIXED):** `_clarified()` calls `_call(prompt, settings, 300, "interview clarify", stage="interview_clarify")`, which sends `temperature=0.3` and `max_tokens=300` through `stage_chat` -> Anthropic chat-compat endpoint with adaptive thinking ON (100% empty replies). `interview_clarify.md` does not forbid non-standard approval terms (`"sign-off"`, `"go-ahead"`, `"green light"`).

### 6. Key findings and root cause

1. **Root cause of Bugs 1 & 5 (Anthropic Haiku 5.5 adaptive thinking on small output budgets):** Anthropic's Claude Haiku 5.5 enables adaptive thinking by default on both `/v1/chat/completions` compatibility and native `/v1/messages`, and counts thinking tokens inside `max_tokens`. Short JSON-output tasks (`ops_answer` at `192` tokens, `interview_clarify` at `300` tokens) exhaust the cap inside hidden thinking and return `content: ""` or truncated JSON (`stop_reason: "max_tokens"`). On native `/v1/messages`, passing `"thinking": {"type": "disabled"}` (without `temperature`, which Haiku 5.5 native Messages rejects on certain configurations, and without `output_config.effort`) eliminates thinking-token exhaustion immediately, cuts `ops_answer` errors from `33%` to `2%`, halves latency (`1.14s → 0.51s`), and restores `interview_clarify` from `0/6` to `6/6`.
2. **Root cause of Bug 1 silent-abstention hazard (`main.py:194-205`):** When `ops_answer` receives a truncated/malformed JSON reply, `except (...)` falls through to `return Selection(fallback.indices, cost)`, returning up to 12 arbitrary candidate sentences! If the question had NO valid answer in the candidate pool, truncation converts a truthful abstention (`[]`) into 12 wrong sentences shown to the employee. Truncated/malformed replies MUST trigger backup retry (or explicit error logging + safe failure), never silent `fallback.indices` on truncation when a backup exists, and `ops_answer` truncation must be logged distinctly from truthful `[]`.
3. **Root cause of Bug 3 (`ops_blind_verify` Decision model vs citation requirement):** `liquid/d1.3-ultra` is a Decision model served ONLY on OpenRouter `/api/alpha/decisions` (it returns HTTP 400 on `/v1/chat/completions`). However, `/api/alpha/decisions` returns probability distributions over discrete choices (`still_waiting`, `answered`, `superseded`, `unclear`) and does NOT emit free-form `supporting_span_ids` lists. Look at `fold_obligations.py:451-458`:
   - For `still_waiting` or `unclear`, `supporting_span_ids = ()` is valid!
   - For `answered` or `superseded`, `supporting_span_ids` MUST contain one or more span IDs from `later_spans = [s for s in data.spans if s.span_id != data.opening_span_id]`.
   - **Clean two-step solution using Decisions API + optional structured fallback:** When `decisions.is_decision_model(model, settings)` is true:
     1. Call `decisions.post_decision()` with a 4-choice verdict question (`still_waiting`, `answered`, `superseded`, `unclear`) using `obligation_blind_verify.md` as instructions and the formatted spans as state.
     2. If the winning verdict is `still_waiting` (with clear margin, e.g. `>= 0.50`) or `unclear` -> return `BlindDecision(verdict=verdict, supporting_span_ids=())` directly at `$0.009/1k` in `~130 ms`!
     3. If the winning verdict is `answered` or `superseded`: identify the supporting later span(s) either by a bounded second Decisions call over the later span IDs (`choice` over `str(s.span_id)` for each later span, up to a cap of e.g. 24 spans — choosing any span whose support probability >= 0.50, or top span if clearly supported), OR if there are >24 spans or no clear span winner, delegate to the configured generative fallback (`backup`) with the explicit `BlindDecision` JSON schema! And whenever a generative model (primary or fallback) runs `_ask_ops`, ALWAYS pass `TypeAdapter(BlindDecision).json_schema()` plus the explicit enum contract in `obligation_blind_verify.md`!
4. **Root cause of Bug 2 (`observation_read.md` drift):** Having the schema only appended inside `brain/__main__.py` means `extract_observations.py`'s `prompt_hash = sha256(PROMPT_PATH.read_bytes())` does not change when the schema changes, and the prompt text itself still says *"numbered clauses"* while the JSON array is 0-based. Moving the 0-based index rule and 6 valid `ObservationKind` names directly into `observation_read.md` fixes both the prompt-vs-payload contradiction and `prompt_hash` provenance.

### 7. Approaches considered and REJECTED, and why

1. **Simply raising `max_tokens` on `ops_answer` (e.g. `192 → 2000`) and `interview_clarify` (`300 → 2000`) while keeping adaptive thinking ON — REJECTED.**
   - Why: Even with a larger budget, hidden thinking more than doubles latency (`1.14s → 0.51s` when off on `ops_answer`, eating into the 5-second Ask Oracle timeout) and inflates output-token cost by 10–15× (`$0.50/M` output tokens spent on hidden reasoning for a 10-token JSON array `[0, 3]`).
2. **Routing `ops_blind_verify` solely to Decisions API without extracting `supporting_span_ids` — REJECTED.**
   - Why: `fold_obligations.py:_supported_closure()` strictly rejects `answered`/`superseded` with empty `supporting_span_ids`, turning every valid closure into `blind_read_unclear` and breaking overdue-alert suppression.
3. **Allowing `ops_embed` to fail over automatically from `perplexity/pplx-embed-v2-context-9b` to `perplexity/pplx-embed-v2-context-0.6b` at query time — REJECTED.**
   - Why: Stored `ops.evidence_span.embedding` vectors were generated by `9b`; querying a `9b` HNSW index with a `0.6b` vector compares incompatible embedding spaces and silently returns garbage cosine distances. Falling back to lexical-only hybrid retrieval (`return []`, current behavior) is strictly safer than cross-model vector search.
4. **Hardcoding `claude-haiku-5-5` or `liquid/d1.3-ultra` checks by literal string — REJECTED.**
   - Why: Violates 2026-12-11 owner ruling (`#1363`) and fails `ops.seats.assert_zero_hardcoded_models()`. Always branch on provider/capability helpers (`base_url == ANTHROPIC_BASE_URL`, `decisions.is_decision_model(model, settings)`), never hardcoded model IDs.
5. **Bundling prompt caching (`cache_control`) or Ask Oracle multi-turn UI into this bug-fix plan — REJECTED.**
   - Why: Violates single-responsibility scope; fixing the 5 baseline bugs first gives a clean, measurable before/after baseline before layering caching and multi-turn history in the next PR.

### 8. Design decisions already made, and their reasoning

- **LOCKED (2027-01-01, owner ruling):** Working accurately first, privacy/retention hardening later (`docs/owner-rulings.md`). Do NOT block live verification or native API routing on ZDR/retention flags.
- **LOCKED (2026-12-11, `#1363`):** Zero hardcoded model IDs in Oracle code. All model routing uses POP Admin seats (`ops_seat` / `stage_model`) and provider capability checks (`decisions.is_decision_model`, `resolve_provider`).
- **LOCKED (2026-12-30, `standard-terms.md`):** Use POP's exact approval terms (`concept approval`, `PPS approval`, `pre-production approval`, `production approval`, `buyer approval`), never `"sign-off"`, `"go-ahead"`, or `"green light"`.
- **LOCKED (2027-01-01, this plan):** On Anthropic Direct short-output structured calls (`ops_answer`, `interview_clarify`), disable hidden thinking via native `/v1/messages` (`"thinking": {"type": "disabled"}`) using a shared, provider-gated internal flag (`_anthropic_thinking="disabled"` or `disable_thinking=True`) that is silently dropped for non-Anthropic providers so failover never breaks with HTTP 400.
- **LOCKED (2027-01-01, this plan):** `ops_embed` does NOT fail over to a different embedding model at query time; if the primary embed call fails, returning `[]` (lexical hybrid search) is the locked safe behavior.
- **OPEN (implementer's judgment within Step 3):** For `ops_blind_verify` when a Decision model returns `answered` or `superseded`, the implementer may either (a) run a single batched Decisions call scoring each candidate later span's support probability (`<= 24` spans) and fall back to the generative backup if ambiguous/over 24 spans, OR (b) use Decisions as the fast `still_waiting`/`unclear` gate and invoke the generative backup only on `answered`/`superseded` closures to extract exact `supporting_span_ids`. Criteria: prefer whichever passes all adversarial span-citation tests with zero false closures and minimal latency/cost (option (b) is simpler and guarantees exact span selection on complex threads; option (a) avoids generative calls completely when spans are <= 24).

---

## Part 3 — How to build it

### 9. The plan — numbered, ordered, executable steps

> **Execution rules:** No step may introduce an automated wait/hold > 30 minutes. No step may be future-dated — run all verification and live proofs manually immediately after deploy to finish and close the same day.

#### Step 1 — Add provider-safe Anthropic thinking-disabled support (`lead-only`)
- **Role & reason:** `lead-only` — touches core shared LLM router (`llm.py`, `anthropic_batch.py`, `stage_chat.py`) used by every AI call in Oracle; a bug here can break unrelated stages or provider failover.
- **Dependencies:** None (start here).
- **Target files & exact changes:**
  1. `apps/brain/brain/anthropic_batch.py` (`_native_request`, lines `121-175`):
     - Allow `"thinking_mode"` (or `"disable_thinking"`) in the allowed keys set at line `123`.
     - If `body.get("disable_thinking") is True`: set `params["thinking"] = {"type": "disabled"}` and do NOT set `output_config["effort"]` (mutually exclusive with adaptive thinking).
     - Keep existing `reasoning_effort` adaptive behavior untouched when `disable_thinking` is falsy.
  2. `apps/brain/brain/llm.py` (`_post_chat_to`, `gate_payload_for_provider`, `post_chat_with_rescue`, lines `420-480, 1560-1580, 1866-1955`):
     - Support an internal payload key `_disable_thinking: bool = False`.
     - Pop `_disable_thinking` in `_post_chat_to()` right beside `_anthropic_effort` (line `1873`).
     - When `_disable_thinking` is truthy and `base_url == ANTHROPIC_BASE_URL`: set `body["disable_thinking"] = True` AFTER `gate_payload_for_provider`, and route the synchronous request through `anthropic_batch.MESSAGES_URL` (`x-api-key` + `anthropic-version`, `anthropic_batch._native_request(body)`, and `anthropic_batch._as_chat_completion(data, batch=False)`), mirroring `native_effort`.
     - When `_disable_thinking` is truthy and `base_url != ANTHROPIC_BASE_URL` (e.g., OpenRouter, OpenAI, Meta, Straitly, GLM, SubQ): **silently ignore it** (do NOT raise an error like `_anthropic_effort` does, so stage failover to a non-Anthropic backup works seamlessly!). Also pop `_disable_thinking` cleanly or keep it safe across fallback dispatch in `post_chat_with_rescue`.
     - On `attempt == 0` empty-reply rescue in `_post_chat_to` (line `2060`): preserve `disable_thinking` if it was set rather than re-injecting OpenRouter `reasoning`.
  3. `apps/brain/brain/stage_chat.py` (`stage_chat`, `ops_chat`, lines `22-135`):
     - Add optional `disable_thinking: bool = False` keyword parameter to both `stage_chat()` and `ops_chat()`. When `True`, set `payload["_disable_thinking"] = True`.
- **Expected behavior:** Any caller passing `disable_thinking=True` to `stage_chat` or `ops_chat` sends `{"thinking": {"type": "disabled"}}` to Anthropic native `/v1/messages` when routed to Anthropic Direct, and degrades cleanly to a standard chat request on every other provider without raising or sending unknown keys.
- **Verification gate:** You'll know it worked when `uv run --directory apps/brain pytest tests/test_anthropic_batch.py tests/test_llm.py tests/test_stage_chat.py -q` passes including new tests asserting (a) Anthropic Direct sends `thinking: {"type": "disabled"}` to `/v1/messages` and returns normalized text, (b) OpenRouter/OpenAI/Meta routes never receive `disable_thinking` or `_disable_thinking` (nor any future nested `cache_control` fields inside content parts, since `llm.py:592-599` only filters top-level keys) and never raise, and (c) raising `max_tokens` remains a safe belt-and-suspenders guard if thinking cannot be disabled on a fallback model.

#### Step 2 — Fix `ops_answer` 192-token thinking truncation, truncation handling, and Decision-model fallback (`lead-only`)
- **Role & reason:** `lead-only` — reshapes live Ask Oracle answer selection and abstention safety on `/ops/answer`, where a mistake returns unrelated passages on abstention queries.
- **Dependencies:** Step 1.
- **Target files & exact changes:**
  1. `apps/brain/brain/main.py` (`_live_ops_seat` -> `selector`, lines `165-225`):
     - In `choose_with()`: pass `disable_thinking=True` to `stage_chat.ops_chat(...)` and raise `max_tokens` modestly from `192` to `256` (still tiny and fast with thinking off, eliminates edge-case truncation on 12 two-digit indices).
     - Check `decisions.is_decision_model(model, settings)` inside `choose_with()` (same pattern as `is_reranker(model)`): when `ops_answer` (primary or fallback, e.g., `liquid/d1.3-ultra`) is a Decision model, score candidate sentences via `decisions.post_decision()` (a bounded `choice` per candidate or compact index-selection question matching `2026-12-31-oracle-v4-verify-answer-grade-privacy.md`, returning `[]` when no candidate clears the relevance threshold) instead of sending a Decision model to `/v1/chat/completions` (which returns HTTP 400)!
     - Also update `attempts` construction at lines `210-217`: treat Decision models the same as rerankers when splitting `(model, backup)` into sequential `attempts` so `ops_chat` never tries to fall back from a chat model directly into a Decision model inside `llm.py`!
     - Distinguish **malformed/truncated output** from **truthful `[]`** at lines `194-205`: inspect `finish_reason == "length"` or JSON parse failure; log a distinct structured warning (`ops_answer_invalid_selection reason=truncated|malformed`), and raise so the outer `for candidate, chat_backup in attempts` loop actually retries the configured `backup` instead of silently returning `fallback.indices` (first 12 rows) on the very first truncated attempt! Only after ALL configured candidates fail should `choose()` fall back safely (and NEVER treat a truncated primary reply on an abstention question as valid without trying backup first).
- **Expected behavior:** Live `ops_answer` on Haiku 5.5 completes in ~0.5s with thinking disabled and near-zero truncation; if Haiku fails or truncates, `liquid/d1.3-ultra` fallback runs cleanly via `/api/alpha/decisions` instead of crashing with HTTP 400.
- **Verification gate:** You'll know it worked when `uv run --directory apps/brain pytest tests/test_ops_answer_live_wiring.py tests/test_ops_answer.py -q` passes including all new adversarial tests in the table below.

#### Step 3 — Fix `ops_blind_verify` Decision-model 400 and explicit `BlindDecision` schema/enum contract (`lead-only`)
- **Role & reason:** `lead-only` — governs overdue obligation alerts and closure verification (`fold_obligations.py` safety boundary: zero false closures).
- **Dependencies:** Step 1.
- **Target files & exact changes:**
  1. `apps/brain/ops/prompts/obligation_blind_verify.md`:
     - Explicitly state the required JSON output contract directly in the prompt file so `prompt_hash` tracks it:
       - JSON object with exactly two keys: `verdict` and `supporting_span_ids`.
       - Permitted `verdict` values (exact lowercase strings): `"still_waiting"`, `"answered"`, `"superseded"`, `"unclear"`.
       - `supporting_span_ids`: JSON array of integer span IDs drawn ONLY from the supplied later evidence spans (never the opening span ID); MUST be non-empty when `verdict` is `"answered"` or `"superseded"`, and `[]` when `"still_waiting"` or `"unclear"`.
       - Raw JSON only, no markdown fences or extra prose.
  2. `apps/brain/brain/__main__.py` (`_check_overdue`, lines `580-632`):
     - Extract a clean, unit-testable helper `_verify_blind_obligation(settings, model, backup, prompt, data, before_send) -> BlindDecision` so tests can exercise both Decision-model and generative-model paths without spinning up the maintenance loop.
     - When `decisions.is_decision_model(model, settings)` is true:
       - Run `before_send` rights check first.
       - Call `decisions.post_decision()` with the 4-choice verdict question (`still_waiting`, `answered`, `superseded`, `unclear`) using `obligation_blind_verify.md` + formatted opening request & spans.
       - If the winning verdict is `still_waiting` or `unclear`: return `BlindDecision(verdict=verdict, supporting_span_ids=())` directly.
       - If the winning verdict is `answered` or `superseded`: obtain valid `supporting_span_ids` from `later_spans` (either via a bounded Decisions span-support check when `len(later_spans) <= 24`, OR by calling `_ask_ops` with `backup` and the full `TypeAdapter(BlindDecision).json_schema()` — see Open Decision in §8; if `backup` is unset or returns invalid span IDs, fail closed to `BlindDecision(verdict="unclear", supporting_span_ids=())`, NEVER an unsupported closure!).
       - On Decisions API transport/HTTP failure, fall back cleanly to `backup` via `_ask_ops` (if `backup` is set and not itself a Decision model).
     - Whenever `_ask_ops` runs for `ops_blind_verify` (primary generative model or generative fallback): append `TypeAdapter(BlindDecision).json_schema()` (matching `_read_item` in `f456e058`) and pass `disable_thinking=False` (or keep full 2,500-token budget; note that with explicit schema in the bake-off, Haiku got **0/208 errors** and **94.2% accuracy** at 2,500 tokens!).
- **Expected behavior:** `_check_overdue()` (active when `brain_proactive_jobs_enabled` is on, `__main__.py:591-592`) never sends `liquid/d1.3-ultra` to `/v1/chat/completions`, runs Decision verification cleanly via `/api/alpha/decisions`, always provides valid `supporting_span_ids` for closures (failing closed to `unclear` if unsupported), and gets zero schema parse errors on Haiku fallback.
- **Verification gate:** You'll know it worked when `uv run --directory apps/brain pytest tests/test_ops_obligation_fold.py tests/test_ops_worker_readiness.py tests/test_decisions.py -q` passes including all new blind-verify routing & schema adversarial tests.

#### Step 4 — Align `observation_read.md` contract & `prompt_hash` (`helper-ok`)
- **Role & reason:** `helper-ok` — exact two-file prompt + unit-test alignment with zero architectural choices.
- **Stop-and-ask trigger:** Stop and ask the lead if any existing test in `apps/brain/tests/` asserts an exact hardcoded SHA-256 of `observation_read.md` or exact legacy wording (`"numbered clauses"`).
- **Dependencies:** None (can run in parallel with Steps 1–3).
- **Target files & exact changes:**
  1. `apps/brain/ops/prompts/observation_read.md`:
     - Replace `"Read the numbered clauses in the focal span."` with `"Read the 0-based `clauses` array in the focal span (index 0 is the first clause)."`
     - Explicitly list the six valid `ObservationKind` literals (`"request_opened"`, `"request_answered"`, `"promise_made"`, `"change_requested"`, `"decision_made"`, `"blocker_reported"`) and note that `clause_index` is a 0-based integer matching `clauses[clause_index]`, `target_request_key` is a supplied open request key or `"unclear"`, and the reply must be a raw JSON array (`[]` if none).
  2. `apps/brain/brain/__main__.py` (`_read_item`, lines `513-527`): keep the `observation_list.json_schema()` suffix intact as defense-in-depth.
- **Expected behavior:** `observation_read.md` itself is self-consistent with `ReadInput.clauses` and `ObservationDraft`, and its updated `prompt_hash` distinguishes post-fix observations from pre-fix rows.
- **Verification gate:** You'll know it worked when `uv run --directory apps/brain pytest tests/test_ops_obligation_fold.py tests/test_ops_isolation.py -q` passes and a new test asserts `observation_read.md` contains all 6 `ObservationKind` enum names and `"0-based"`.

#### Step 5 — Regression-test `ops_embed` `input_type="query"` & lock no cross-model failover (`helper-ok`)
- **Role & reason:** `helper-ok` — pure regression test + one-line clarifying comment on `main.py:119`; no behavior change to the already-landed PR `#3426` fix.
- **Stop-and-ask trigger:** Stop and ask the lead if `embed._embeddings_payload` fails on any non-Perplexity model currently tested in `tests/test_embed.py` or `tests/test_ops_embed_backfill.py`.
- **Dependencies:** None (can run in parallel with Steps 1–4).
- **Target files & exact changes:**
  1. `apps/brain/brain/main.py:118-127`: add a brief inline comment explaining why the second tuple element (`fallback_model`) is intentionally ignored on `ops_embed` (querying a 9B vector index with a 0.6B query vector mixes incompatible vector spaces; returning `[]` to fall back to lexical search is safer).
  2. `apps/brain/tests/test_ops_answer_live_wiring.py`: add unit tests asserting `seat.embed("question")` sends `"input_type": "query"` for `perplexity/pplx-embed-v2-context-9b`, returns the 1,024-dim vector, and returns `[]` (without calling a different fallback model) on HTTP 400/503 or wrong vector dimensionality.
- **Verification gate:** You'll know it worked when `uv run --directory apps/brain pytest tests/test_ops_answer_live_wiring.py tests/test_embed.py tests/test_ops_embed_backfill.py -q` passes.

#### Step 6 — Fix `interview_clarify` 300-token thinking truncation & POP standard terms (`helper-ok`)
- **Role & reason:** `helper-ok` — exact two-file edit (`converse.py` and `interview_clarify.md`) + unit tests using Step 1's `disable_thinking=True`.
- **Stop-and-ask trigger:** Stop and ask the lead if any existing test in `tests/test_interview_conversation.py` or `tests/test_interview_agent.py` mocks `_call` with a strict positional/keyword signature that breaks when adding `disable_thinking`.
- **Dependencies:** Step 1.
- **Target files & exact changes:**
  1. `apps/brain/brain/interview/converse.py` (`_call` lines `161-184`, `_clarified` lines `533-559`):
     - Add optional `disable_thinking: bool = False` keyword parameter to `_call()` and forward it to `stage_chat(..., disable_thinking=disable_thinking)`.
     - In `_clarified()`: pass `disable_thinking=True` AND raise the cap from `300` to `CONVERSE_MAX_TOKENS` (`1500`, matching `converse.py:45`) so even if a fallback model keeps reasoning enabled it never truncates to empty JSON.
     - Add a lightweight post-check beside `followup.invented_names(...)` rejecting forbidden non-standard approval synonyms (`"sign-off"`, `"sign off"`, `"go-ahead"`, `"green light"`, case-insensitive) so the 2-try loop retries or safely falls back to `restate`.
  2. `apps/brain/brain/prompts/interview_clarify.md`:
     - Add one sentence requiring POP's standard approval terms (`concept approval`, `PPS approval`, `pre-production approval`, `production approval`, `buyer approval`) and explicitly forbidding `"sign-off"`, `"go-ahead"`, and `"green light"`.
- **Verification gate:** You'll know it worked when `uv run --directory apps/brain pytest tests/test_interview_conversation.py tests/test_interview_agent.py tests/test_interview_zh.py -q` passes including new tests proving `interview_clarify` passes `disable_thinking=True` and rejects `"sign-off"`.

#### Step 7 — Full validation, PR, merge, deploy SHA check, and manual live proof (`lead-only`)
- **Role & reason:** `lead-only` — owns integration verification, GitHub PR/merge, Coolify deploy SHA verification, and live-API proof.
- **Dependencies:** Steps 1–6.
- **Exact actions:**
  1. Run full local checks:
     - `uv run --directory apps/brain pytest tests/test_anthropic_batch.py tests/test_llm.py tests/test_stage_chat.py tests/test_ops_answer_live_wiring.py tests/test_ops_answer.py tests/test_ops_obligation_fold.py tests/test_ops_worker_readiness.py tests/test_ops_isolation.py tests/test_ops_seats.py tests/test_embed.py tests/test_ops_embed_backfill.py tests/test_interview_conversation.py tests/test_interview_agent.py -q`
     - `uv run --directory apps/brain mypy ops/`
     - `uv run --directory apps/brain python -c "from ops.seats import assert_zero_hardcoded_models; assert_zero_hardcoded_models(); print('OK')"`
  2. Commit on a fresh worktree branch from `origin/main` (check `git var GIT_COMMITTER_IDENT`), push, open a PR signed with `ai-gh-signature`, queue merge (`gh pr merge <pr> --auto`), and wait cleanly for CI + merge (`bin/ai-pr-wait <pr>`).
  3. After merge, verify Coolify deployed the exact merged SHA on BOTH `oracle-api` and `oracle-worker` (`GET /version` -> `sha == worker_sha == <merged_sha>`, `GET /health/ready` -> `200 {"db": true, "worker": true}`).
  4. **Run manual live proof immediately (do NOT defer or soak):**
     - Run a live smoke against `POST /ops/answer` (including both an answerable operational question and an out-of-scope abstention question) and verify `ops.query_trace` / logs show valid Haiku selection in `< 2s` with zero `ops_answer_invalid_selection` truncation warnings and valid `ops_embed` vector retrieval (zero HTTP 400 `ops_stage_dropped stage=ops_embed`).
     - Run a bounded live read-only check of `_verify_blind_obligation` against POP Admin's live `ops_blind_verify` primary (`liquid/d1.3-ultra`) and fallback (`anthropic-direct/claude-haiku-5-5`) on synthetic spans confirming HTTP 200 and valid `BlindDecision` (with valid `supporting_span_ids` on closure and zero HTTP 400 chat refusals).
     - Run a bounded live smoke of `_clarified` (read-only, no Teams send) confirming non-empty JSON clarification on Haiku 5.5 at 300 tokens with zero forbidden approval terms.
  5. Update this plan's STATUS table with exact commit SHA, CI run URL, and live-proof verification file, mark completed, and retire the companion `HANDOFF.d/` file per `AGENTS.md` §3a.
- **Verification gate:** You'll know it worked when CI is green, PR is merged, `oracle-api` and `oracle-worker` report the merged SHA on `/version`, all 5 live proofs pass with zero 400s or thinking truncations, and STATUS is updated.

#### Adversarial-cases table (trust-boundary inputs & model replies)

| External input / boundary | Hostile or failure case | Named test proving safe handling |
| --- | --- | --- |
| Anthropic `/v1/messages` response on `ops_answer` | Reply hits `stop_reason="max_tokens"` with truncated JSON `[0, 1` on an abstention query | `test_ops_answer_live_wiring.py::test_ops_answer_truncated_primary_retries_backup_instead_of_returning_unselected_rows` |
| `ops_answer` model reply | Out-of-range index `[99]`, negative index `[-1]`, boolean `[true]`, or prompt-injected prose inside evidence | `test_ops_answer_live_wiring.py::test_ops_answer_rejects_out_of_range_and_non_int_indices` |
| `ops_answer` POP Admin fallback = Decision model | Primary chat model fails; backup is `liquid/d1.3-ultra` (must route to `/api/alpha/decisions`, never `/v1/chat/completions`) | `test_ops_answer_live_wiring.py::test_ops_answer_decision_fallback_uses_decisions_api` |
| `ops_blind_verify` POP Admin primary = Decision model | Primary is `liquid/d1.3-ultra`; must NEVER call chat completions; `answered` verdict with missing/invalid `supporting_span_ids` must fail closed to `unclear` | `test_ops_worker_readiness.py::test_blind_verify_decision_primary_routes_to_decisions_and_requires_later_span_ids` |
| `ops_blind_verify` generative reply | Model returns `{"verdict": "closed", ...}` (invalid enum) or cites `opening_span_id` as closure proof | `test_ops_worker_readiness.py::test_blind_verify_rejects_invalid_verdict_and_opening_span_closure` |
| `llm._post_chat_to` with `_disable_thinking=True` | Fallback routes from Anthropic Direct to OpenRouter / OpenAI / Meta (unknown `disable_thinking` key would cause HTTP 400) | `test_llm.py::test_disable_thinking_routes_anthropic_native_and_strips_on_other_providers` |
| `ops_embed` OpenRouter response | Primary `perplexity/pplx-embed-v2-context-9b` returns HTTP 400/503 or wrong vector length (512 != 1024); must return `[]` and NOT invoke a different fallback embedding model | `test_ops_answer_live_wiring.py::test_ops_embed_sends_perplexity_query_input_type_and_never_mixes_fallback_model` |
| `interview_clarify` model reply | Reply uses forbidden non-standard term `"sign-off"` or `"green light"`, or invents an employee name not in question/why | `test_interview_conversation.py::test_interview_clarify_disables_thinking_and_rejects_forbidden_terms` |

### 10. Tests required

**New unit tests to add (exact names):**
- `apps/brain/tests/test_anthropic_batch.py`:
  - `test_native_request_disable_thinking_emits_disabled_without_effort`
- `apps/brain/tests/test_llm.py`:
  - `test_disable_thinking_routes_anthropic_native_and_strips_on_other_providers`
- `apps/brain/tests/test_stage_chat.py`:
  - `test_stage_chat_and_ops_chat_forward_disable_thinking_flag`
- `apps/brain/tests/test_ops_answer_live_wiring.py`:
  - `test_ops_answer_passes_disable_thinking_and_256_cap`
  - `test_ops_answer_truncated_primary_retries_backup_instead_of_returning_unselected_rows`
  - `test_ops_answer_rejects_out_of_range_and_non_int_indices`
  - `test_ops_answer_decision_fallback_uses_decisions_api`
  - `test_ops_embed_sends_perplexity_query_input_type_and_never_mixes_fallback_model`
- `apps/brain/tests/test_ops_worker_readiness.py`:
  - `test_blind_verify_decision_primary_routes_to_decisions_and_requires_later_span_ids`
  - `test_blind_verify_rejects_invalid_verdict_and_opening_span_closure`
  - `test_blind_verify_prompt_and_worker_include_verdict_enum_and_schema`
- `apps/brain/tests/test_ops_obligation_fold.py`:
  - `test_observation_read_prompt_declares_zero_based_clauses_and_all_observation_kinds`
- `apps/brain/tests/test_interview_conversation.py`:
  - `test_interview_clarify_disables_thinking_and_rejects_forbidden_terms`

**Existing suites that must stay green:**
```powershell
uv run --directory apps/brain pytest tests/test_anthropic_batch.py tests/test_llm.py tests/test_stage_chat.py tests/test_ops_answer_live_wiring.py tests/test_ops_answer.py tests/test_ops_obligation_fold.py tests/test_ops_worker_readiness.py tests/test_ops_isolation.py tests/test_ops_seats.py tests/test_embed.py tests/test_ops_embed_backfill.py tests/test_interview_conversation.py tests/test_interview_agent.py tests/test_decisions.py -q
uv run --directory apps/brain mypy ops/
```

### 11. Constraints, standing rules, and gotchas in force

- **Zero hardcoded model IDs (`#1363`, `ops.seats.assert_zero_hardcoded_models`):** Never write `claude-*`, `liquid/d1.3-ultra`, `perplexity/*`, etc. in `apps/brain/ops/` or new routing logic; use `decisions.is_decision_model()`, `base_url == ANTHROPIC_BASE_URL`, and POP Admin seats.
- **Keep `apps/brain/ops/` isolated from `apps/brain/brain/`:** `test_ops_isolation.py` bans legacy imports into `ops/`; all provider/HTTP routing changes stay in `apps/brain/brain/` (`llm.py`, `anthropic_batch.py`, `stage_chat.py`, `main.py`, `__main__.py`, `interview/converse.py`), while `apps/brain/ops/prompts/*.md` hold pure prompt specs.
- **Anthropic Haiku 5.5 native `/v1/messages` gotcha:** Do NOT pass `temperature` to Anthropic native Messages (Haiku 5.5 rejected `temperature=0.3` with HTTP 400 in the swarm; `gate_payload_for_provider` already drops `temperature`/`top_p` on `ANTHROPIC_BASE_URL` — verify it stays dropped!).
- **Task gates & Git discipline:** Declare `ai-task-gates start --class code --base origin/main` before editing, recheck `ai-task-gates check --before ship`, verify `git var GIT_COMMITTER_IDENT` is `Albert Hazan <u2giants@users.noreply.github.com>`, work in a dedicated worktree branch, open a PR signed with `ai-gh-signature`, never push directly to `main`, never `--admin` or `--squash`.
- **Never commit or print secrets.**
- **No band-aids or silent failures:** Log distinct error reasons for truncated replies vs truthful empty arrays; never swallow a Decision-model 400 silently.
- **Live proof required before closing:** Deploy via Coolify, confirm `/version` SHA parity on both `oracle-api` and `oracle-worker`, and run the live smoke checks in Step 7 immediately (no future-dating).

### 12. Access and environment

- **Repo & branch:** `u2giants/theoracle`, branch from latest `origin/main` (at or after `84e7f233`).
- **Local Python runtime:** `uv run --directory apps/brain pytest ...` (CPython 3.12 via `uv`).
- **Live production URLs:** Web `https://oracle.designflow.app`; Coolify brain service (`oracle-api` & `oracle-worker`) on `hetz`.
- **1Password credentials (vault `vibe_coding`, titles only — NEVER paste values):**
  - OpenRouter test key: `OpenRouter API Key - The Oracle TESTS ONLY ($10 a day)`
  - Direct Anthropic Haiku key: `ai provider api keys openai deepseek claude` (field `claude anthropic Oracle API Key haiku-only`)
  - POP Admin live seat reader: `Supabase Runtime Keys - shared POP database (production)` or `Supabase DB login oracle_ai_routing_runtime - shared POP database (production, Oracle AI routing)`
  - Coolify deploy/read token: `Coolify API token - Oracle read-only observer (theoracle, experiments)` / `Coolify API token - Oracle deploy - release sessions only (theoracle)`
  - Brain shared token: `Oracle Brain shared token - The Oracle (BRAIN_SHARED_TOKEN)`
  - Ashburn Postgres runtime credentials: `Oracle Ashburn Postgres Runtime & Backup Credentials - oracle-db-ash-1 (production)`

---

## Part 4 — Landing it

### 13. Definition of done + risks and open questions

**Definition of done:**
- [ ] All 7 STATUS rows checked off with concrete artifacts (test output, commit SHA, CI run ID, live-proof output).
- [ ] All new and existing pytest suites + `mypy ops/` + `assert_zero_hardcoded_models()` pass cleanly.
- [ ] PR opened, signed, CI green, merged into `main`.
- [ ] Coolify `oracle-api` and `oracle-worker` both report the merged commit SHA on `/version` and `200` on `/health/ready`.
- [ ] Manual live proof verified on production/live endpoints for `ops_answer`, `ops_blind_verify`, `ops_extract`, `ops_embed`, and `interview_clarify` (zero HTTP 400s, zero thinking truncations).
- [ ] Companion handoff `HANDOFF.d/2027-01-01T2120Z-edge-dev-antigravity-oracle-v4-prompt-routing-bugs-plan.md` retired per `AGENTS.md` §3a and this plan marked `status: done`.

**Risks & rollback:**
- *Risk:* Anthropic native `/v1/messages` request format differs subtly from chat-compat on an edge case (e.g., `response_format` or stop sequences). *Mitigation:* Step 1 restricts native thinking-disabled routing strictly to callers explicitly passing `disable_thinking=True` (`ops_answer` and `interview_clarify`), leaving every other stage's transport unchanged; rollback is a single git revert commit on `main`.
- *Risk:* `ops_answer` Decision-model fallback (`liquid/d1.3-ultra`) has a slightly different relevance threshold than Haiku. *Mitigation:* Only fires when primary Haiku fails or truncates; log every fallback activation so threshold tuning can be checked against live traffic.
- *Risk:* Updating `observation_read.md` changes `prompt_hash` for future `ops_extract` observations. *Mitigation:* Intentional and desired — `ops.observation` is append-only and forward-only (`Q49`), so changing `prompt_hash` cleanly tags post-fix observations without triggering historical re-reads.

**Open questions:**
- None blocking implementation. The only implementer judgment call is Step 3's choice between 2-step Decisions span scoring vs Decisions-gate + generative closure fallback (criteria locked in §8).

---

## Mandatory self-audit (implementation-plan-writer gate)

1. **Could a brand-new AI session with no project knowledge and no context from this conversation execute this plan to perfection, without asking me anything?**
   - **Yes.** §§1–4 give the business goal, app stack, trigger, and exact in/out scope; §§5–6 cite exact `file:line` anchors verified at `origin/main` `84e7f233` (including what PRs `#3422` and `#3426` already fixed vs what remains broken); §§7–8 lock every non-obvious boundary (zero hardcoded models, no cross-model embedding fallback, no caching scope creep) and state the exact criteria for the one open choice in Step 3; §§9–10 name every target file, helper, adversarial case, and pytest command; §12 names exact 1Password titles.
2. **Does the plan carry every piece of background, nuance, and reasoning I currently hold — including what we ruled out and why?**
   - **Yes.** §3 and §6 capture the exact swarm numbers (`30/90` and `25/60` `ops_answer` truncations, `256/540` `ops_extract` errors, `HTTP 400` + `67/208` `ops_blind_verify` errors, `6/6` `interview_clarify` empty replies, and the live catch that `ops_answer`'s POP Admin fallback is also `liquid/d1.3-ultra`), §5 notes the concurrent PRs `#3422`/`#3426` so nothing is re-done blindly, and §7 explicitly records all 5 rejected approaches and why.
3. **Is the ultimate goal stated clearly enough that the implementer could make a correct judgment call if a step turns out to be wrong?**
   - **Yes.** §1 states the plain-English operational outcome for every single seat and explicitly declares *"If a step conflicts with this goal, the goal wins — stop and flag it."*

Self-audit result: **PASS** (13/13 sections present, every checklist item verified YES).

---

## Lead launch prompt

```markdown
You are the lead session implementing `plan_oracle_v4_live_prompt_and_routing_bugs.md` in `u2giants/theoracle`.

1. Read first (in order):
   - `AGENTS.md`
   - `plan_oracle_v4_live_prompt_and_routing_bugs.md` (STATUS table first, then all 13 sections)
   - `HANDOFF.d/2027-01-01T2120Z-edge-dev-antigravity-oracle-v4-prompt-routing-bugs-plan.md`
   - Delegation rules: https://github.com/popcre/ai-devops/blob/main/templates/system/model-tier-delegation.md

2. Before editing anything, create a fresh Git worktree from latest `origin/main`, run `ai-task-gates start --class code --base origin/main`, and verify `git var GIT_COMMITTER_IDENT` is `Albert Hazan <u2giants@users.noreply.github.com>`.

3. Execute in dependency order:
   - **Lead executes directly (`lead-only`):** Step 1 (shared Anthropic thinking-disabled route in `llm.py`, `anthropic_batch.py`, `stage_chat.py`), Step 2 (`ops_answer` fix + Decision fallback in `main.py`), Step 3 (`ops_blind_verify` Decision routing + `BlindDecision` schema in `__main__.py` and `obligation_blind_verify.md`).
   - **Delegate to your harness's lower-tier helper (`helper-ok`):** Step 4 (`observation_read.md` alignment), Step 5 (`ops_embed` regression tests & fallback guard comment), and (after Step 1 lands) Step 6 (`interview_clarify` `disable_thinking=True` + POP standard-terms guard). Steps 4 and 5 can run in parallel while you do Step 1.
   - **Helper rules:** Each helper returns finished work or an evidenced blocker; helpers make zero design decisions, never merge or post to GitHub, must stop and ask you immediately if their step's stop-and-ask trigger fires, and are taken back if stuck for 30 minutes.
   - **Lead verifies every helper diff and re-runs every gate itself.**

4. **Lead executes Step 7 directly:** run the full pytest suite in §10, `mypy ops/`, and `assert_zero_hardcoded_models()`; commit, push, open a signed PR, enable auto-merge (never `--admin` or `--squash`), wait for merge + Coolify deploy `/version` SHA parity on `oracle-api` and `oracle-worker`, run all live smoke proofs immediately (no future-dating), update the plan's STATUS table with exact artifacts, and retire `HANDOFF.d/2027-01-01T2120Z-edge-dev-antigravity-oracle-v4-prompt-routing-bugs-plan.md`.
```
