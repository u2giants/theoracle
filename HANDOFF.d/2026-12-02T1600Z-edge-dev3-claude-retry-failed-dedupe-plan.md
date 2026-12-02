# Handoff: retry-failed duplicate fix (plan written, not started)

Plan: [../plan_retry_failed_dedupe.md](../plan_retry_failed_dedupe.md). Read its STATUS table first and start at Step 1.

Context: on 2026-12-02 (#801), the "Retry failed jobs" button requeued about 116 copies of whole-company jobs. They held up 4,255 source reads. The extra copies were cancelled by hand. The plan fixes the button so it retries at most one copy per job and payload. Albert asked for the plan on 2026-12-02 at 10:49 AM EST.

Delete this file and the plan when the plan's done-list is complete.
