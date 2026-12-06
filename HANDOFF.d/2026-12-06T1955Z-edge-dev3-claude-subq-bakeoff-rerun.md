---
issue: 768
status: OPEN
repo: u2giants/theoracle
---

# Oracle: SubQ bake-off rerun (waiting on SubQ's limits)

Consolidated 2026-12-06 (about 2:55 PM EST). The source handoff names no issue; `768` is used as the Oracle umbrella and the record is under `evals/bakeoffs/`. Low priority and externally blocked.

## 0. Owner decisions

Albert owns sending the complaint email to SubQ asking for higher concurrency limits (drafted in Albert's forked session, NOT sent as of 2026-12-02 8:31 PM EST). Settled: Albert approved sending real company data to SubQ for this test and approved the rerun ("Yes, rerun then", 2026-12-02).

## 1. Goal and done-when

Rerun SubQ vs current models across Oracle's batch stages once SubQ raises Savant's concurrency limit, and give Albert one verdict per stage (win/tie/loss, mean scores, invented-fact counts, latency, error rate) compared with the 2026-12-02 baseline.

## 2. Verified state (2026-12-06)

Two rounds were run and blind-graded 2026-12-02: verdict "not adopted, too slow / concurrency-limited, quality at parity". Record: https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/subq-2026-12.md (landed by PR https://github.com/u2giants/theoracle/pull/997, merged 2026-12-06). No Oracle code or model seat changed. Whether SubQ replied is unknown.

## 3. Steps

1. Check https://docs.subq.ai/using-the-api/rate-limits/ and ask Albert (one plain sentence) whether SubQ replied or he sent the email. If limits are unchanged, stop and report `Blocked —` waiting on SubQ.
2. If limits are higher: rebuild inputs with `build.py` and `build_grade.py` (in the bake-off folder), run `run.py` at the new concurrency, blind-grade with shuffled A/B, report per stage.
3. Delete this handoff once the verdict is reported to Albert.

## 4. Traps

- OpenRouter: every saved key blocks Anthropic/OpenAI models through the account guardrail (only z-ai passed); never change the guardrail. The Anthropic key item returned 401; Meta (Muse) key returned 401, so relations used gpt-6-luna as stand-in (re-check).
- 12 concurrent Savant calls gave 429 then timeouts; use 2 concurrent with a 900 s timeout.
- Credentials (1Password `vibe_coding`, inject only via `op_run`): SubQ item "subq api key for subq.ai SubQ Snap and SubQ Savant", field credential; OpenAI item "ai provider api keys...", field `openai_chatGPT_Oracle`; GLM same item, field "z.ai GLM API Key"; DB item "Supabase DB Direct URL - The Oracle (CURRENT PROD...)", field `oracle_session_pooler` (the direct URL is IPv6-unreachable from edge-dev3).

## 5. Source handoff replaced

- 2026-12-06T1925Z-edge-dev3-claude-subq-bakeoff-rerun.md

## 6. Windows notes

`build.py`, `build_grade.py`, `run.py` are in the repo's `evals/bakeoffs/` area (verify the exact folder); run with Python on Windows. Any scratch inputs built on edge-dev3 are lost; rebuild them. Session-pooler host is used because the direct DB host is IPv6-only.

## Next-session prompt

```
Repo: u2giants/theoracle. Fresh worktree off main; read AGENTS.md first.
Read this handoff from the repo's HANDOFF.d on GitHub: the file named *-edge-dev3-claude-subq-bakeoff-rerun.md. Also read evals/bakeoffs/subq-2026-12.md.
Issue: https://github.com/u2giants/theoracle/issues/768 (umbrella; no dedicated issue).
First: check the SubQ rate-limits page and ask Albert in one plain sentence whether SubQ replied. If limits did not change, report Blocked and stop. Otherwise follow the steps. 120 words max to Albert, plain words, times in EST.
```
