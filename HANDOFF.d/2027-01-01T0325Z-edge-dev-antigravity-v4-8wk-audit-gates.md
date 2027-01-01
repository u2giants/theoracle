---
summary: "Handoff for 2026-12-31 8-week Oracle transcript audit adding cutover wiring and connector/provider gates (Steps 3.4, 4.4, 7.4, 8.0, 8.3 detachment, #604) to #3324."
kind: handoff
status: open
read-when: executing or auditing Oracle v4 (#3324, #3325-#3332, #3358) cutover wiring, retained connector hardening, or interview-bot reactivation gates (#604)
---

# Handoff: 8-Week Oracle Transcript Audit Cutover Gates (`#3324`)

- **Status:** Plan updated on `main` (PR `#3363` + child-issue links) with four new linked child sub-issues under parent `#3324`: Stage 3B (`#3368`), Stage 4B (`#3369`), Stage 7C (`#3370`), and Stage 8A (`#3371`), plus parked interview-bot reactivation gates on `#604`.
- **Owning plan:** [`plan_oracle_greenfield_operational_brain.md`](../plan_oracle_greenfield_operational_brain.md) (read `STATUS`, `§6` item 7, and Steps `3.4`, `4.4`, `7.4`, `8.0`, `8.3` first).
- **Predecessor handoff:** Retained [`2026-12-31T2228Z-edge-dev-antigravity-greenfield-operational-brain-plan.md`](2026-12-31T2228Z-edge-dev-antigravity-greenfield-operational-brain-plan.md) (do not delete until its downstream stages complete under `AGENTS.md` §3a).

## What this session verified and added

1. **8-week transcript audit (`2026-11-05` to `2026-12-31`, sanitized — zero raw transcript text published):**
   - Screened `6,431` Oracle-related transcript segments via `google/gemini-decision-2` (ZDR) down to `3,471` trouble segments across `828` sessions.
   - Organized independently into `68` shortcomings (Codex Sol `medium`) and `71` shortcomings (DeepSeek V4.1 Flash), then audited code-by-code against `#3324` and `main`: `1` addressed in plan+code, `3` plan-only awaiting empirical blind trials/benchmarks, `57` partial, `7` missed, plus `10` net-new DeepSeek operational failure modes.
2. **Five live integration seams verified directly in code at `d49d779d` and added as explicit plan steps:**
   - **Stage 3B (`#3368`, Step 3.4, extends `#3327`):** Live collector-to-`ops` intake/sheet/withdrawal bridge (`0` production callers of `ops.intake_adapter.ingest_message`, `ops.sheets.store_sheet_rows`, `record_coverage_window` exist yet) + retained connector hardening (Graph mail 401/404, ClickUp 401/Docs/files, skipped Teams chats, Recall transcripts, PDF/image page completeness, OPS-14 attachment handoff, automated-notice skip receipts, withdrawal write-race safety).
   - **Stage 4B (`#3369`, Step 4.4, extends `#3328`):** Scheduled read-only production Master-Spine and event sync adapters + ColdLion pre-pack quantity/factory-link/RFQ-supersession reconciliation + ClickUp `OPS-11` archive-vs-delete history + immutable `ops.calc_run` operand receipts.
   - **Stage 7C (`#3370`, Step 7.4, extends `#3331`):** Public `/api/mcp` cutover to `opsTools` (eliminating silent `2,000`-char truncation), pooled `oracle_ops` DB access (`restricted=True`), live `app.state` POP Admin seat wiring, non-JSON privacy screening, bitemporal/speaker/file receipts, `/map/ops` section fault isolation, and Entra `return_to`/sign-out/auth-email checks.
   - **Stage 8A (`#3371`, Step 8.0 + Step 8.3 prerequisite, prepares `#3332`):** Wire `ops.migrate`, `ops.queue` (reserved fresh-work capacity + rights re-check before paid calls and commits), scheduled `ops.analytics_igraph`, and proactive alert outbox into `brain/__main__.py`; capability-specific readiness + graceful release drain + paired Vercel/Coolify SHA checks; Meta negative-cache credential-generation invalidation + 402/429/empty-reply/Voyage 4 Lite resilience + unified reconciled spend alerts; plus detaching all `28` retained `mail_copies.py`/`retract.py` references to `cmap.held_report`, `cmap.entity`, `cmap.mention`, and `cmap.relation` with post-drop withdrawal rehearsal before `#3332` runs `010_drop_retired_cmap_graphrag.sql`.
   - **Parked on `#604`:** Interview-bot flood caps, one-shot/misfiled reply routing, restart-safe conversation state, admin preview vs. send mismatch, new employees starting unpaused, and weekly quota drift remain gated behind the 2026-12-13 interview hold.

## Next session starts here

Open [`plan_oracle_greenfield_operational_brain.md`](../plan_oracle_greenfield_operational_brain.md) `STATUS` and execute the next `⬜ open` steps in dependency order (`Stage 2.1` live Ashburn Postgres cutover -> `3.4` -> `4.4` -> `5.1`/`5.3` -> `7B` -> `7.4` -> `8.0` -> `8.2` -> `8.3`), retiring this handoff once Steps `3.4`, `4.4`, `7.4`, `8.0`, and `8.3` land with live proof.
