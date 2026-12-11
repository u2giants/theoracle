---
summary: "June 2026 extraction model bake-off on the diagram test document (gpt-4o-mini, gpt-4.1-mini, Gemini 2.5 Flash variants, Gemini 3.1 Flash Lite) and the vision side-finding."
kind: archive
status: done
read-when: a handoff or the test-code plan cites the 2026-06-26 extraction bake-off or why Gemini 2.5 Flash won extraction
---

# Extraction model bake-off (2026-06-26)

Source: moved from docs/history/test_code_changes.md on 2026-12-11

From `HANDOFF.md` (2026-06-26 "extraction bake-off", same test doc `9d09fa89…`), with **vision held constant at `qwen/qwen3-vl-235b-a22b-thinking`** and each extraction model isolated into a one-element pool (so fail-over couldn't hide failures):

| Extraction model | Claims | Notes |
|---|---|---|
| `gpt-4o-mini` | 9 | thin |
| `gpt-4.1-mini` | 12 | thin |
| **`google/gemini-2.5-flash`** | **54** | **winner: best type variety, captured conditional branches, faithful verbatim edge quotes, 59.8s** |
| `vertex/gemini-2.5-flash` | 52 | all flat dependency claims |
| `gemini-3.1-flash-lite` | 5 | very thin |

**Vision side-finding from HANDOFF (important):** `google/gemini-2.5-flash` vision is ~3× faster than qwen3-vl (33s vs ~90s) and gave the richest extraction, **but** it labeled some person-lanes by *department* — e.g. it dropped "Carlos" as an owner. qwen3-vl was kept specifically because it does **person-level lane attribution**. This is exactly the kind of quality difference Test 2 must quantify, not eyeball.
