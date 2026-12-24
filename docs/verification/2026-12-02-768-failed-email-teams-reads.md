---
summary: "#768 proof: causes of failed email/Teams reads, fix (PR 890), release 51964d0e, before/after counts (counts only)."
kind: proof
status: done
read-when: "investigating failed email or Teams reads, or checking what PR 890 fixed"
---

# Failed email and Teams reads — #768

## Causes (before, 2026-12-02 2:25 PM EST)

| Cause | Email | Teams |
|---|---|---|
| Embeddings call failed after retries (provider bursts 07:00 and 10:00 UTC) | 2,459 | 13 |
| Intake gate skipped on purpose (`dropped:gate` / `dropped:marketing`) | 551 | 57 |
| One empty chat line failed the whole thread | 7 | 23 |
| **Failed total** | **3,017 of 10,739 (28.1%)** | **93 of 981 (9.5%)** |

`extracting`: 217 email sources, every one with its extraction job queued (waiting in line, not stuck).

## Fix — PR 890, merge 51964d0e

- Embeddings: 5 tries with 2/4/8/16 s waits, not 3 tries back to back.
- Empty chat turns are skipped; a thread with no text at all still fails.
- New `read_state = 'skipped'` (migration 054) for deliberate intake-gate drops.

Released 7:14 PM EST: drain, Coolify deployment `usruthuphjtr0osjee83r5kn`, `/health` ok/db/graph true, undrain. `/jobs/retry-failed` requeued 30 jobs (28 `read_source`, the empty-line threads). Embedding failures had already been requeued and re-read before the release.

## After (7:21 PM EST, 180 s after release)

| | Email | Teams |
|---|---|---|
| Failed | 6 of 12,520 (0.05%) | 22 of 1,080 (2.0%) |
| Skipped (on purpose) | 551 | 57 |
| Extracting, without a queued job | 0 | 0 |

All 28 remaining failed sources have a queued `read_source` retry on the fixed code.
