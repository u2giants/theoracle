---
summary: The answer's sentence check on GLM-5.3 Flash at default and low effort; low is faster and cheaper but more lenient, so equal quality is not shown.
kind: proof
status: current
read-when: changing the model or effort of the answer's sentence check or rewrite
---

# Support check: default against low effort (2026-12-25)

**Question (release coordinator, #1920):** does low effort judge as well as the default on real answers?

**Sample.** 200 sentences from stored answers (67 with the stored cited quote, 133 with the closest passage of the cited sources) and 60 controls, the same sentences with another answer's passage. Fixed by seed; two full passes.

**Model and route.** `z-ai/glm-5.3-flash` on OpenRouter, no-retention hosts, temperature 0, 800 tokens, JSON reply; default sends no reasoning field, low sends `effort: low`. The central host block list did not load in the harness.

**Truth.** Controls must be refused. The 10 real sentences where accept and refuse differed were judged blind by the session that ran the test (one judge, not a human).

| | default | low |
| --- | --- | --- |
| median / p95 seconds (pass 1) | 2.3 / 5.5 | 0.7 / 1.5 |
| real sentences with no verdict (of 200) | 52 | 1 |
| controls accepted | 0 | 0 |
| same accept/refuse across the two passes | 111 of 115 | 179 of 192 |
| disputed, goes beyond the passage, accepted (10 runs) | 13 of 36 | 29 of 60 |
| disputed, sound, accepted (10 runs) | 19 of 25 | 38 of 40 |
| cost per 1,000 checks | $0.20 | $0.05 |

Default against low on real sentences both answered: same accept/refuse 137 of 147 (pass 1) and 132 of 148 (pass 2).

**Decision.** Not equal: low is more lenient on borderline sentences. The release coordinator decides. Today a default check that returns nothing is already asked again at low effort.

## Evidence archive

`Dropbox/ai/bake-offs/theoracle/2026-12-25-support-effort.zip`, 16 files, SHA-256 `fa6893d71f6243eb`. Holds company text; kept out of this repository.
