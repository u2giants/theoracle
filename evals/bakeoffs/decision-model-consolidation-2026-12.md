---
summary: "Live 2026-12-01 benchmark results behind consolidating Decisions on OpenRouter liquid/d1.3-ultra and retiring scaledown.ai: accuracy, latency, reliability, price per candidate function."
kind: archive
status: done
read-when: a decision or plan cites the 2026-12-01 decision-model benchmark or the scaledown.ai retirement evidence
---

# Decision-model benchmark (2026-12-01)

Source: moved from docs/decisions/2026-12-01-consolidate-d13-ultra-retire-scaledown.md on 2026-12-11
Source: moved from plan_context_layer_and_messy_stream_brain.md on 2026-12-11

## Live 189-call head-to-head

Live 189-call head-to-head benchmark on frozen POP Creations Oracle data. OpenRouter `liquid/d1.3-ultra` outperformed `scaledown.ai` on:

- Accuracy: `77.5%` top-1 / `97.5%` top-3 function assign; `84.9%` intake gate with `0/10` knowledge drops; `16/16` Teams reply/intent/profile check; `12/12` `noul` document-date pre-screen.
- Speed: `175–269 ms` p50 vs `409–17,615 ms`.
- Reliability: `0` errors vs `ReadTimeout`/`429`/`504`.
- Price: `~$0.01–$0.03/1k` vs `$0.02–$0.09/1k` (OpenRouter ScaleDown).

Neither decision model was safe for `contradictions` (`3/16`–`5/16` conflict recall), blind entity merging (`15–25%` critical false merges), or answer `H1` grounding (`5/8`–`6/8`). Those stages stayed on generative seats.

The 2026-12-08 public matched comparison (Liquid 133/145, Gemini 131/145, Snap 126/145) is in [subq-2026-12.md](subq-2026-12.md#decision-models-on-public-oracle-examples--2026-12-08).
