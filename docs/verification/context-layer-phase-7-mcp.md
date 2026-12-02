---
summary: "Steps 7.1 and 7.2 proof: read-only Company Map MCP endpoint, 5-tool lazy registry, nine capabilities with provenance and untrusted-text wrapping, daily ceiling, tests and live state."
kind: proof
status: done
read-when: continuing plan_context_layer_and_messy_stream_brain.md Step 9.2 (MCP capability #10), connecting an outside assistant to the Company Map, or changing the MCP surface
---

# Phase 7 — read-only Company Map MCP: verification

Issue #768, plan `plan_context_layer_and_messy_stream_brain.md` Steps 7.1 and 7.2. Synthetic fixtures only; no company text below.

## Shipped

| Step | PR | Merge commit | CI |
|---|---|---|---|
| 7.1 endpoint, token, 5 tools, ceiling, web pass-through | [#839](https://github.com/u2giants/theoracle/pull/839) | `f0719ddd` | brain tests run `46838086223` (pass), web build run `46838086248` (pass) |
| 7.2 nine capabilities, provenance, untrusted wrapping | [#843](https://github.com/u2giants/theoracle/pull/843) | `497c2faa` | brain tests run `46840296589` (pass), web build run `46840296521` (pass) |

Code: `apps/brain/brain/api/mcp.py` (protocol, auth, ceiling, five tools), `apps/brain/brain/api/mcp_capabilities.py` (nine capabilities), `apps/web/app/api/mcp/[transport]/route.ts` (pass-through), table `cmap.mcp_usage` in `sql/051_constitution_and_glossary.sql`.

## Tests (`apps/brain/tests/test_mcp.py`, 15 passing locally and in CI)

- `test_mcp_rejects_missing_wrong_and_brain_shared_token`: unset token 503; missing, wrong, non-bearer, empty and `BRAIN_SHARED_TOKEN` 401; `x-brain-token` header 401; MCP token equal to shared token 503.
- `test_mcp_tools_list_exact_five_readonly`: exactly `health`, `list_capabilities`, `tool_search`, `get_capability_details`, `invoke_tool`, all `readOnlyHint`.
- `test_mcp_daily_call_and_spend_ceiling_blocks_answer_tool_only`: spend and call ceilings return JSON-RPC `-32001` for answer tools only; lookups and `health` keep working; a new UTC day resets.
- `test_mcp_initialize_and_protocol`: initialize, notifications 202, ping, unknown method, parse error, batch, `GET` 405.
- `test_registry_holds_nine_hidden_readonly_capabilities`, `test_tool_search_finds_capabilities`, `test_get_capability_details_for_every_capability`, `test_invoke_tool_every_capability_returns_provenance` (all 8 provenance keys; retracted source never returned; no rows written), `test_quote_fields_are_wrapped_as_untrusted_data` (an injection string planted in every text field appears only inside `untrusted_source_text`), `test_invoke_tool_bad_arguments_and_bounds` (unknown capability, bad ids, bad mode, SQL-like search text, limit capped at 50).

## Live

Token: 1Password `vibe_coding` item `Oracle MCP bearer token - The Oracle Company Map read-only MCP (production)` (`op://vibe_coding/egs6lqy6x2nj52msyl2iixyuoy/ORACLE_MCP_TOKEN`), set in Coolify `oracle-brain` env on 2026-12-02 3:24 AM EST. Takes effect with the next brain release.

Released 2026-12-02 3:22-3:24 AM EST: brain image `497c2faa` (Coolify deployment `uzdlbnckqifnibtioylffmmt`), after draining and waiting for `running == 0`; undrained afterwards and jobs resumed. Health `{"ok":true,"db":true,"graph":true}`.

Live checks through the public endpoint `https://oracle.designflow.app/api/mcp/mcp` (counts only):

- No token 401, wrong token 401, `BRAIN_SHARED_TOKEN` 401.
- `tools/list` returns exactly the five tools; `list_capabilities` returns 9.
- `list_business_functions` 5 functions; `list_open_contradictions` 5 items with 10 provenance rows; `search_decisions_and_precedents` 1 decision with 1 provenance row; `get_company_constitution_and_glossary` returns the constitution (0 canonical terms yet).
- `cmap.mcp_usage` row for 2026-12-02: 7 calls, $0.00.
- `ask_company_map` returned the clear JSON-RPC error `-32602 the Company Map could not answer: frontier answer failed after retries`. The MCP path works; the answer model call itself failed in production at 3:23 AM EST. This is the shared answer path, not MCP code. No `surface = 'mcp'` trace row exists yet because a failed answer writes none.
