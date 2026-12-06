# SubQ bake-off rerun (waiting on SubQ limits)

## 1. Goal
Rerun the SubQ vs current-model test across Oracle's batch stages once SubQ raises Savant's concurrency limit, then give Albert a single verdict per stage.

## 2. State
Done 2026-12-02: two rounds run and blind-graded; verdict "not adopted, too slow / concurrency-limited, quality at parity". Full record: [subq-2026-12.md](https://github.com/u2giants/theoracle/blob/main/evals/bakeoffs/subq-2026-12.md). No Oracle code or model seat was changed.

## 3. Blocker
SubQ must raise limits. A complaint email was drafted in Albert's forked session (not sent, as of 2026-12-02 8:31 PM EST). Albert owns sending it.

## 4. Next action
1. Check https://docs.subq.ai/using-the-api/rate-limits/ (or ask Albert whether SubQ replied).
2. If limits are higher: rebuild inputs with build.py + build_grade.py, run run.py at the new concurrency, blind-grade with shuffled A/B, report per stage.

## 5. Credentials (1Password vibe_coding, inject only via op_run)
SubQ: item "subq api key for subq.ai SubQ Snap and SubQ Savant", field credential. OpenAI: item "ai provider api keys…", field openai_chatGPT_Oracle. GLM: same item, field "z.ai GLM API Key". DB: item "Supabase DB Direct URL - The Oracle (CURRENT PROD…)", field oracle_session_pooler (direct URL is IPv6-unreachable from edge-dev3).

## 6. Tried and failed
- OpenRouter: every saved key blocks Anthropic/OpenAI models via account guardrail (only z-ai passed). The Anthropic key item returns 401. Meta (Muse) key returns 401, so relations used gpt-6-luna as the stand-in.
- 12-concurrent Savant calls: 429, then timeouts. Use 2 concurrent with a 900 s timeout.

## 7. Verify
Per-stage win/tie/loss, mean scores, invented-fact counts, latency and error rate, compared with the 2026-12-02 baseline in the record.

## 8. Owner decisions
Albert approved sending real company data to SubQ for this test, and approved the rerun ("Yes, rerun then", 2026-12-02).

## 9. Retention
Delete this file once the rerun verdict is reported to Albert.
